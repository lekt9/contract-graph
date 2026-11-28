---
name: drive
description: Declare and verify standing contracts, drive a session to completion, or configure proactive contract checks and repair.
argument-hint: "<outcome and constraints>"
---

Outcome requested: $ARGUMENTS

Use this command prefix for the current Claude Code session.

```sh
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/contract.py" --project "${CLAUDE_PROJECT_DIR}" --session "${CLAUDE_SESSION_ID}"
```

In Antigravity (agy) those variables are unset. Use the installed copy and this conversation's ID, the folder name of its artifact directory (`~/.gemini/antigravity-cli/brain/<conversation-id>/`):

```sh
python3 ~/.gemini/config/plugins/drive-contract/scripts/contract.py --project "<repository root>" --session "<conversation-id>"
```

1. Define a standing guarantee with `declare "<claim>" --name <stable-name> --test <runner> <exact-test-args>`. Declare it in the repository it guards: pass that repository's root as `--project` when the session started elsewhere, and reference only files that stay (never a temporary worktree). Check in the test and its declaration under `.contracts/regressions/`; for several cases of one test template, write a rule in `.contracts/rules/<rule>.json` with `cases` and `{case}` placeholders instead. Give every standing contract a way for the monitor to reach it: `--input '<file-or-glob>'` for the files it reads, or `--on contract.tick` when it watches outside state such as CI or open pull requests. Pin its verifier with `--verifier-input` or `--inline-verifier`. A test is accepted only once it has been seen to fail: declare it before the work so it fails now, or give `--control '<command that breaks what it guards>'` (run on a scratch copy), or declare its `--input` files so an empty-world run can try; `--unqualified '<reason>'` registers one no control can fail, with the reason kept. Use `--action sequence` for a root that needs multiple tests, and attach required children with `--parent <id>`. For a task with several parts, define the original contract first: `plan "<claim>"` prints the witness contracts it needs for its real surfaces (not every contract is a software build), and `declare "<claim>" --action sequence --enforce-witnesses` (optionally `--kind research|action|monitor|workflow|build|custom` and repeatable `--surface unbrowse|http|code|ui|agent|stateful|external-write`) records them. Declare each witness with `--parent <root-id> --name <stable-name> --role <source|execution|behavioral|agentic|surface> --requires <prev-name> --uses-evidence-from <prev-name> --test <runner> <args>`. Put all declaration flags before `--test`.
2. Run `arm <root-id>` and use `iterate <id>` to run its checks bottom-up. Read the actual output and judge the evidence before using `mark <id> --proof "<result and evidence path>"`; for a standing contract the proof must quote at least one whole line of its run log (`.contract-runs/logs/<name>.log`) verbatim. Use `--scope-note` only after accounting for an archived layer gate. Marking an enforced sequence root fails until every generated witness role is satisfied, or waived with `--witness-note "<reason>"`. Inspect the wavefront after a mark and verify the affected claims. Mark the root after its children settle.
3. Use `--requires` and `--uses-evidence-from` for standing dependency and evidence edges. Use `hold <id> --blocked-by <id> --reason "<reason>"`, `--action contract:<id>`, `corroborate <id> <id>`, and `--inhibits <id>` for session relationships. Use `status <id>` to inspect the run. Use `disarm` if a decision or external prerequisite blocks progress.
4. Run `graph` to inspect the standing graph and topic subscriptions. Run `check` for a fresh project check or `check <name>` for one contract and its prerequisites. For deterministic checks, declare `--cache` with complete `--input '<file-or-glob>'` coverage. Inspect `check --affected --plan` before using `check --affected` to reuse passing results.
5. Declare `--on <topic>` for named event subscriptions and `--input '<file-or-glob>'` for file monitoring. Use `event <topic> --id <delivery-id>` or `watch`. For `--repair`, pin verifier files with `--verifier-input` or use `--inline-verifier` for a self-contained test. Set `--repair-command 'python3 generate.py'` for a deterministic routine, `--recall-repair` for an exact repeat, or `--review-only` when the failure needs a decision. The runner verifies proposed patches in a fresh checkout. Redeliver the same topic and ID to resume. Read `.contract-runs/events/` for the results.
6. Run `service install` once per repository to keep its monitor running under launchd: a watcher that checks a contract after its inputs change (`--settle` seconds after the last edit) and a timer that delivers `contract.tick` (`--tick-every`). It runs without repair unless `--repair` is given; `CONTRACT_REPAIR_AGENT=claude` picks Claude Code over Codex for repairs. `service status` lists what it finds failing. Run `view --open` to inspect the live neuron map and task list. The Stop hook holds a session only for contracts it armed or whose files it wrote; the monitor reports the rest at session start. Remove a standing declaration with `remove <name>` only after the guarantee is retired and its dependents are updated.

7. `declare` and a failing `iterate` print `=== RELEVANT SKILLS ===` matched from installed `SKILL.md` catalogs (project `.agents/skills`, `~/.agents/skills`, `~/.claude/skills`). Query them directly with `skills "<claim or topic>"`, `skills <standing-name>` or `skills --all`, and read the matched `SKILL.md` files before implementing or repairing a contract.

Report observed results, the ledger or receipt path, and any unresolved checks. For browser parity, see the [Zeemart example](references/browser-workflow.md) and its [original contract declarations](references/original-contracts.jsonl).
