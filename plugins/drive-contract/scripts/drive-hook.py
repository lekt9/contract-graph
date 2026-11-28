#!/usr/bin/env python3
"""Deliver contract signals to the arming agent session."""

import hashlib
import json
import os
from pathlib import Path
import sys

from drive_session import Run, SATISFIED, node, rows, wave_lines, next_step
from regressions import definitions, load
from scope import reached

MAX_BLOCKS = 40
MAX_STALLS = 2
CODEX = '--codex' in sys.argv[1:]


def send(event, message, warning=None):
    output = {}
    if message and event == 'Stop':
        output.update(decision='block', reason=message)
    elif message:
        output['hookSpecificOutput'] = {
            'hookEventName': event, 'additionalContext': message,
        }
    if warning:
        output['systemMessage'] = warning
    if output:
        print(json.dumps(output))


def monitor_news(run):
    """What the contract monitor last found failing in this project, once per change for this session: the lines
    to show, else None. It never holds the session: the monitor owns those contracts."""
    try:
        from monitor import unresolved
        found = unresolved(run.project)
    except (ImportError, OSError, ValueError):
        return None
    seen = run.directory / f'{run.session}.monitor-seen'
    fingerprint = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest() if found else ''
    try:
        if seen.read_text() == fingerprint:
            return None
    except OSError:
        if not found:
            return None
    if seen.is_symlink():
        return None
    run.directory.mkdir(mode=0o700, exist_ok=True)
    seen.write_text(fingerprint)
    if not found:
        return ['The contract monitor now finds every standing contract passing.']
    lines = [f'The contract monitor finds {len(found)} standing contract(s) failing in {run.project} '
             '(not held on this session; fix only if your task touches them):']
    systemic = sorted(name for name, finding in found.items() if finding.get('systemic'))
    if systemic:
        first = found[systemic[0]]
        lines.append(f'- {len(systemic)} of them share one cause ({first["systemic"]}): {first.get("line", "")} '
                     f'[{", ".join(systemic)}]' + (f' (receipt {first["receipt"]})' if first.get('receipt') else ''))
    for name, finding in sorted(found.items()):
        if name in systemic:
            continue
        lines.append(f'- {name}: {finding["status"]}' + (f' ({finding["class"]})' if finding.get('class') else '')
                     + (f': {finding["line"]}' if finding.get('line') else '')
                     + (f', verified patch waiting: {finding["patch"]}' if finding.get('patch') else '')
                     + (f' (receipt {finding["receipt"]})' if finding.get('receipt') else ''))
    return lines


def handle(event):
    name = event['hook_event_name']
    if name == 'SessionStart':
        project = event['cwd'] if CODEX else os.environ.get('CLAUDE_PROJECT_DIR') or event['cwd']
        news = monitor_news(Run(project, event['session_id'], codex=CODEX))
        if news:
            send(name, '\n'.join(news))
    if name == 'UserPromptSubmit':
        prompt_context(event)
        return
    if name not in {'PostToolUse', 'Stop'}:
        return
    if name == 'PostToolUse' and '/scripts/contract.py' not in event['tool_input'].get('command', ''):
        return

    project = event['cwd'] if CODEX else os.environ.get('CLAUDE_PROJECT_DIR') or event['cwd']
    run = Run(project, event['session_id'], codex=CODEX)
    if not run.state_file.is_file():
        if name == 'Stop':
            check_regressions(run, event, event.get('stop_hook_active', False))
        return
    with run.lock():
        state = run.load()
        root = state.get('root')
        if not root or state.get('stalled'):
            return
        events = rows(run.ledger)
        sources = [row['id'] for row in events[state['cursor']:] if row['event'] == 'satisfied']
        signal = wave_lines(events, sources)
        state['cursor'] = len(events)
        status = node(root)['status']
        if status in SATISFIED | {'rejected'}:
            run.state_file.unlink()
            if name == 'PostToolUse':
                send(name, '\n'.join(['Contract drive settled.'] + signal))
            else:
                regression_stop(run, event.get('stop_hook_active', False))
            return

        if name == 'PostToolUse' and not signal:
            run.save(state)
            return
        registered = standing_names(run.project)
        next_id, fingerprint, removed = next_step(root, events, registered)
        if removed:
            run.state_file.unlink()
            warning = f'Contract drive {root} disarmed after removal or supersession of {", ".join(removed)}.'
            if name == 'Stop':
                regression_stop(run, event.get('stop_hook_active', False), warning=warning)
            else:
                send(name, None, warning)
            return
        if name == 'Stop':
            unchanged = state.get('fingerprint') == fingerprint and event.get('stop_hook_active')
            stalls = state.get('stalls', 0) + 1 if unchanged else 0
            blocks = state.get('blocks', 0)
            if stalls >= MAX_STALLS or blocks >= MAX_BLOCKS:
                state['stalled'] = True
                run.save(state)
                send(name, None, f'Contract drive {root} stalled. Inspect {run.ledger} to see what remains.')
                return
            state.update(fingerprint=fingerprint, stalls=stalls, blocks=blocks + 1)
        run.save(state)

        instructions = [f'Contract drive {root} is open.']
        if signal:
            instructions += ['Wavefront (inspect the affected claims):', *signal]
        if next_id:
            instructions += [
                f'Next ready contract is {next_id}. Continue the task and fix any failed witness.',
                'Inspect the latest evidence. Run a fresh check if needed:',
                run.command('iterate', next_id),
                'If the result genuinely proves the claim, record your judgment with mark '
                'and --proof. A passing command alone cannot close a claim.',
            ]
        else:
            instructions.append('No ready child. Inspect the held or inhibited contracts for a resolvable dependency.')
        instructions += [
            'If you are genuinely blocked, disarm and report the specific blocker:',
            run.command('disarm'),
        ]
        send(name, '\n'.join(instructions))


def prompt_context(event):
    prompt = event.get('prompt', '').strip()
    if not prompt:
        return
    from embed_memory_index import memory_index_key
    if not memory_index_key():
        return
    from semantic_intake import DEFAULT_MODEL, default_adapter, match
    project = Path(event['cwd']).resolve()
    matches = match(project, prompt[:8000], None, DEFAULT_MODEL, default_adapter(), 3, timeout=3)
    candidates = [item['name'] for item in matches if item['similarity'] >= 0.50]
    if candidates:
        paths = ', '.join(f'.contracts/regressions/{name}.json' for name in candidates)
        send('UserPromptSubmit', f'Standing contracts that may apply to this prompt: {paths}\n'
             'Read these guarantees before editing; the Stop hook asks for their checks only if you write their files.')


def standing_names(project):
    try:
        return set(load(project))
    except (OSError, ValueError):
        # Let the CLI surface registry errors during the Stop check.
        return {path.stem for path in definitions(project)}


def check_regressions(run, event, continuation):
    """A session that armed no drive is held only for the contracts its own writes reach (scope.reached)."""
    if not definitions(run.project):
        return
    names = reached(run.project, list(load(run.project).values()), event.get('transcript_path'), event['cwd'],
                    event.get('touched_files') or ())
    if not names:
        news = monitor_news(run)
        if news:
            send('Stop', None, '\n'.join(news))
        return
    with run.lock():
        regression_stop(run, continuation, names=names)


def regression_stop(run, continuation, warning=None, names=None):
    every = standing_names(run.project)
    names = every if names is None else names & every
    if not names:
        send('Stop', None, warning)
        return
    state = run.load(run.regression_file)
    if state.get('disarmed'):
        run.regression_file.unlink()
        return
    if not continuation:
        state = {}
    results = state.pop('results', {})
    failures = [f'{name} (.contracts/regressions/{name}.json)' for name, status in results.items()
                if name in names and status == 'FAIL']
    if names.issubset(results) and all(results[name] == 'PASS' for name in names):
        run.regression_file.unlink(missing_ok=True)
        return
    attempts = state.get('attempts', 0)
    stalls = 0 if results else state.get('stalls', -1) + 1
    if attempts >= MAX_BLOCKS or stalls >= MAX_STALLS:
        send('Stop', None, 'Contract regression check did not settle. Inspect the last check output.')
        return
    run.save({'attempts': attempts + 1, 'stalls': stalls}, run.regression_file)
    check = run.command('check', '--affected') if names == every else run.command('check', *sorted(names))
    instructions = ['Run the project contract checks:', check]
    if failures:
        instructions = [
            'Repair these failing contracts in the implementation:',
            *failures,
            'Keep the declared tests and run the project contract checks again:',
            check,
        ]
    send('Stop', '\n'.join(instructions), warning)


if __name__ == '__main__':
    try:
        handle(json.load(sys.stdin))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f'drive-contract hook: {error}', file=sys.stderr)
