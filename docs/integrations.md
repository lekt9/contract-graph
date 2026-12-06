# Codex and Claude Code

Contract Graph is the project and repository. `drive-contract` remains the plugin ID and skill namespace so existing invocations still resolve. The original `lekt9/drive-contract` repository holds the earlier plugin history.

Install from the private checkout if your client cannot fetch it directly. If either client already points its Contract marketplace at an older checkout, replace that marketplace source before adding this one. Project declarations and session receipts live in each project and follow the same paths after the update.

## Codex

```sh
codex plugin marketplace add /absolute/path/to/contract-graph
codex plugin add drive-contract@contract-archive
```

Start a fresh Codex session. Use `/hooks` to review the plugin's SessionStart, UserPromptSubmit, PostToolUse and Stop hooks. Invoke `$drive-contract:contract-drive` to declare and drive an outcome. Invoke `$drive-contract:contract-graph` to open the live viewer. Invoke `$drive-contract:run-workflow` to run or resume a project workflow with its own command, durable receipts, and standing contract gates.

The native terminal footer shows the current thread's progress, failures, blockers and immediate dependencies. Register the provider on the machine that runs the Codex app server.

```sh
codex mcp add drive-contract-status -- python3 -u /absolute/path/to/contract-graph/plugins/drive-contract/scripts/statusline.py
```

Enable **Custom status line** in `/experimental`, restart Codex and select **Drive Contract** in `/statusline`. For a dedicated profile, save the following as `~/.codex/contracts.config.toml` and start Codex with `codex -p contracts`.

```toml
[features]
tui_extensions_statusline = true

[tui]
status_line_provider = { server = "drive-contract-status", tool = "contract_status" }
```

The prompt hook finds contracts that may apply; the Stop hook asks for the checks of contracts the session armed or wrote. The prompt hook looks up standing contracts in the current project when the client inherits `MEMORY_INDEX_API_KEY` or the local daemon key is available in the user-owned `~/.config/contract-graph/memory-index-api-key` file with mode 0600. It sends up to 8,000 characters of the prompt to the loopback Memory Index daemon (`MEMORY_INDEX_URL`, default `http://127.0.0.1:8082`; a tunnelled daemon such as the deck's answers on its forwarded port), caches embeddings in the project, and adds up to three suggestions to the session context. Suggestions use a cosine cutoff of 0.50 as a heuristic. The hook skips lookup when there is no key, and a lookup failure leaves the session and normal check gate available.

## Claude Code

```sh
claude plugin marketplace add /absolute/path/to/contract-graph
claude plugin install drive-contract@local-contract-archive
```

Start a fresh session and invoke `/drive-contract:drive <outcome>`. The archived Claude wrapper uses macOS `sandbox-exec`. The standing runner, graph and event monitor are also available independently through `scripts/contract.py`.

## Live browser view

From a project, use `view --open` to open the read-only local viewer. Switch between the **Neuron map** and **Task list** and pick a session or the standing graph. Select a contract to inspect its claim, evidence, last check, and incoming or outgoing links. Filter for prerequisites, evidence use, containment, blockers and related session relationships. The view refreshes as check history and the session ledger change. Stop the viewer process with Ctrl+C.

Open `view --tab runs --open` to start on **Runs**. The viewer lists up to 30 recent event deliveries, including file watcher events. Select a delivery to see its result, triggered contracts, individual checks, and receipt path. Select a check to open the corresponding standing contract. The viewer reads the local receipts as the runner updates them.

Use `$drive-contract:build-workflow` to build the product interface and verify its primary user journey. A project can link the running preview from **Open product** by writing `.contract-runs/product-preview.json` with a `url` at `http://127.0.0.1:<port>`. Keep the preview process running while the link is in use.
