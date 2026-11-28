#!/usr/bin/env python3
"""Antigravity lifecycle hook adapter for drive-contract.

agy's hook payloads differ from Claude Code's (`hookEventName`, `conversationId`, `toolCall.args`,
`continuationActive`) and its transcript can't be read here, so this adapter:
1. records each file an edit tool writes, under the file's git root and under the session's working directory, and
   hands those to drive-hook as `touched_files`: a session is held only for contracts those writes reach (scope.py);
2. forwards contract.py commands' PostToolUse to drive-hook for the project they name;
3. on Stop, checks only projects this session armed a drive in or wrote files in, and turns a block into agy's
   `{"decision": "continue"}`, carrying `continuationActive` so a Stop never loops;
4. on SessionStart, injects the contract monitor's report of failing contracts as a system message.
"""

from __future__ import annotations

from contextlib import contextmanager, redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import uuid

import drive_session  # noqa: F401

EDIT_TOOLS = {"write_file", "edit_file", "replace_file_content", "multi_replace_file_content", "write_to_file"}
COMMAND_TOOLS = {"run_command", "bash", "Bash"}


def _load_drive_hook():
    path = Path(__file__).resolve().with_name("drive-hook.py")
    spec = importlib.util.spec_from_file_location("drive_hook", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _session_dir() -> Path:
    override = os.environ.get("DRIVE_CONTRACT_SESSION_DIR")
    base = Path(override) if override else Path(tempfile.gettempdir()) / "drive-contract-agy"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base


@contextmanager
def _session_state(session_id: str):
    directory = _session_dir()
    state_path = directory / f"{session_id}.json"
    lock_path = directory / f"{session_id}.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(state_path.read_text()) if state_path.exists() else {}
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data.setdefault("projects", {})
        yield data
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as tmp:
            json.dump(data, tmp)
            tmp_path = Path(tmp.name)
        tmp_path.replace(state_path)


def _extract_contract_project(command: str, default_cwd: str) -> tuple[str | None, str | None]:
    """Return (project_path, verb) if `command` invokes contract.py, else (None, None)."""
    if "/scripts/contract.py" not in command and "contract.py" not in command:
        return None, None
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    project = None
    verb = None
    verbs = {"declare", "arm", "disarm", "hold", "corroborate", "iterate", "mark", "status", "check", "graph", "remove"}
    for i, tok in enumerate(tokens):
        if tok == "--project" and i + 1 < len(tokens):
            project = tokens[i + 1]
        elif tok.startswith("--project="):
            project = tok.split("=", 1)[1]
        elif tok in verbs and verb is None:
            verb = tok
    resolved = str(Path(project or default_cwd).resolve()) if (project or default_cwd) else None
    return resolved, verb


def _extract_tool_name(payload: dict) -> str:
    tool_call = payload.get("toolCall") or {}
    return str(
        tool_call.get("name")
        or tool_call.get("toolName")
        or payload.get("toolName")
        or payload.get("tool_name")
        or ""
    )


def _extract_edited_path(payload: dict) -> str | None:
    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or payload.get("tool_input") or {}
    if not isinstance(args, dict):
        return None
    for key in ("Path", "path", "TargetFile", "file_path", "filePath"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_command(payload: dict) -> str:
    tool_call = payload.get("toolCall") or {}
    args = tool_call.get("args") or payload.get("tool_input") or {}
    if not isinstance(args, dict):
        return ""
    return str(args.get("CommandLine") or args.get("command") or "")


def find_git_root(path: Path) -> Path | None:
    """The nearest enclosing git checkout (a `.git` directory, or a worktree's `.git` file)."""
    current = path if path.is_dir() else path.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _projects_for_file(file_path: Path, cwd: Path) -> list[Path]:
    """Every project whose contracts this write might reach: the file's git checkout, and the session's working
    directory when the file is inside it (an umbrella folder such as ~/work can hold contracts too). scope.py then
    keeps only the contracts whose inputs match."""
    found = []
    git_root = find_git_root(file_path)
    if git_root is not None:
        found.append(git_root.resolve())
    try:
        file_path.resolve().relative_to(cwd.resolve())
        found.append(cwd.resolve())
    except ValueError:
        pass
    return list(dict.fromkeys(found))


def _run_drive_hook(drive_hook, translated: dict) -> dict | None:
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            drive_hook.handle(translated)
    except Exception as error:
        print(f"drive-contract agy-hook: {error}", file=sys.stderr)
        return None
    raw = buf.getvalue().strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def handle_payload(payload: dict) -> dict:
    event_name = payload.get("hookEventName") or payload.get("hook_event_name") or ""
    if event_name not in {"PostToolUse", "Stop", "SessionStart"}:
        return {}

    raw_cwd = payload.get("cwd") or (payload.get("workspacePaths") or [os.getcwd()])[0]
    cwd = Path(raw_cwd).resolve()
    raw_session_id = payload.get("conversationId") or payload.get("session_id") or "default"
    try:
        session_id = str(uuid.UUID(str(raw_session_id)))
    except ValueError:
        session_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, str(raw_session_id)))

    drive_hook = _load_drive_hook()

    if event_name == "SessionStart":
        out = _run_drive_hook(drive_hook, {"hook_event_name": "SessionStart", "cwd": str(cwd), "session_id": session_id})
        context = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext")
        return {"injectSteps": [{"systemMessage": {"systemMessage": context}}]} if context else {}

    if event_name == "PostToolUse":
        tool_name = _extract_tool_name(payload)
        cmd = _extract_command(payload)
        edited = _extract_edited_path(payload)

        with _session_state(session_id) as state:
            projects = state["projects"]
            if edited and (tool_name in EDIT_TOOLS or not tool_name):
                file_path = Path(edited)
                if not file_path.is_absolute():
                    file_path = (cwd / file_path).resolve()
                for proj in _projects_for_file(file_path, cwd):
                    key = str(proj)
                    entry = projects.setdefault(key, {"edited_files": [], "dirty": False, "stop_blocked": False})
                    files = entry.setdefault("edited_files", [])
                    norm = str(file_path)
                    if norm not in files:
                        files.append(norm)
                    entry["dirty"] = True
                    entry["stop_blocked"] = False

            if cmd:
                contract_proj, verb = _extract_contract_project(cmd, str(cwd))
                if contract_proj and Path(contract_proj).is_dir():
                    entry = projects.setdefault(contract_proj, {"edited_files": [], "dirty": False, "stop_blocked": False})
                    if verb in {"arm", "declare"}:
                        entry["dirty"] = True
                        entry["stop_blocked"] = False
                    elif verb == "disarm":
                        entry["dirty"] = False
                        entry["stop_blocked"] = False
                    # Forward contract.py PostToolUse to drive-hook on the ACTUAL target project
                    _run_drive_hook(
                        drive_hook,
                        {
                            "hook_event_name": "PostToolUse",
                            "cwd": contract_proj,
                            "session_id": session_id,
                            "tool_input": {"command": cmd},
                        },
                    )
        return {}

    # Stop event: scope checks strictly to projects this session armed or edited.
    payload_continuation = bool(payload.get("continuationActive", payload.get("stop_hook_active", False)))
    with _session_state(session_id) as state:
        projects = state["projects"]
        candidates: list[str] = []

        # 1. Always check any known project (or cwd) where THIS session has an armed drive state file
        probe_dirs = list(dict.fromkeys([*projects.keys(), str(cwd)]))
        for proj_str in probe_dirs:
            proj_path = Path(proj_str)
            if not proj_path.is_dir():
                continue
            try:
                run = drive_session.Run(proj_path, session_id)
                if run.state_file.is_file() and proj_str not in candidates:
                    candidates.append(proj_str)
            except (OSError, ValueError):
                continue

        # 2. Check projects where THIS session actually edited files or had an unsettled Stop block
        for proj_str, entry in projects.items():
            if not Path(proj_str).is_dir():
                continue
            if (entry.get("dirty") or entry.get("stop_blocked")) and proj_str not in candidates:
                candidates.append(proj_str)

        # 3. If opened directly on a single repo (NOT a non-git umbrella workspace) and nothing was tracked
        #    yet (e.g. legacy session), only check if this session has a ledger or active regression file there.
        if not candidates:
            try:
                run = drive_session.Run(cwd, session_id)
                if run.ledger.exists() or run.regression_file.exists():
                    candidates.append(str(cwd))
            except (OSError, ValueError):
                pass

        for proj_str in candidates:
            entry = projects.setdefault(proj_str, {"edited_files": [], "dirty": False, "stop_blocked": False})
            continuation = payload_continuation or bool(entry.get("stop_blocked", False))
            translated = {
                "hook_event_name": "Stop",
                "cwd": proj_str,
                "session_id": session_id,
                "stop_hook_active": continuation,
            }
            if entry.get("edited_files"):
                translated["touched_files"] = list(entry["edited_files"])

            out = _run_drive_hook(drive_hook, translated)
            if out and out.get("decision") == "block" and out.get("reason"):
                entry["stop_blocked"] = True
                return {"decision": "continue", "reason": out["reason"]}

            # Settled cleanly for this project
            entry["dirty"] = False
            entry["stop_blocked"] = False
            entry["edited_files"] = []

    return {}


def main():
    try:
        payload = json.load(sys.stdin)
    except (OSError, ValueError):
        print("{}")
        return
    result = handle_payload(payload)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
