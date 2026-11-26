---
name: contract-graph
description: Open the live Drive Contract graph and task list for this Codex project. Use when the user asks to see contracts, blockers, dependencies, or the contract neuron map.
---

Run this command from the thread's project directory. Resolve the script relative to this skill.

```sh
python3 /absolute/plugin/path/scripts/contract.py --codex --project "/absolute/thread-starting-directory" view --open
```

Give the command about a second to print the viewer URL and leave its process available while the user inspects it. Return the exact URL so the user can reopen the same view. The viewer is local and read-only. It refreshes as normal Drive Contract commands record events. Use the session selector to switch threads or view only standing tests. Open a different project only when the user asks for it.
