#!/usr/bin/env python3
"""Deliver contract signals to the arming agent session."""

import json
import os
import sys

from drive_session import Run, SATISFIED, node, rows, wave_lines, next_step
from regressions import definitions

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


def handle(event):
    name = event['hook_event_name']
    if name not in {'PostToolUse', 'Stop'}:
        return
    if name == 'PostToolUse' and '/scripts/contract.py' not in event['tool_input'].get('command', ''):
        return

    project = event['cwd'] if CODEX else os.environ.get('CLAUDE_PROJECT_DIR') or event['cwd']
    run = Run(project, event['session_id'], codex=CODEX)
    if not run.state_file.is_file():
        if name == 'Stop':
            check_regressions(run, event.get('stop_hook_active', False))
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
        registered = {path.stem for path in definitions(run.project)}
        next_id, fingerprint, removed = next_step(root, events, registered)
        if removed:
            run.state_file.unlink()
            warning = f'Contract drive {root} disarmed after removal of {", ".join(removed)}.'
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


def check_regressions(run, continuation):
    if not definitions(run.project):
        return
    with run.lock():
        regression_stop(run, continuation)


def regression_stop(run, continuation, warning=None):
    names = {path.stem for path in definitions(run.project)}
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
    instructions = ['Run the project contract checks:', run.command('check', '--affected')]
    if failures:
        instructions = [
            'Repair these failing contracts in the implementation:',
            *failures,
            'Keep the declared tests and run the project contract checks again:',
            run.command('check', '--affected'),
        ]
    send('Stop', '\n'.join(instructions), warning)


if __name__ == '__main__':
    try:
        handle(json.load(sys.stdin))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f'drive-contract hook: {error}', file=sys.stderr)
