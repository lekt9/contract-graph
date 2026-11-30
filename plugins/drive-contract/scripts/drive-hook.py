#!/usr/bin/env python3
"""Deliver contract signals to the arming agent session."""

import hashlib
import json
import os
import sys

from drive_session import Run, SATISFIED, node, rows, wave_lines, next_step
from regressions import definitions, load
from scope import reached, session_writes, writes_digest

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
                scoped_stop(run, event)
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
                scoped_stop(run, event, warning=warning)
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


def check_regressions(run, event, continuation=None):
    """A session that armed no drive is held only for the contracts its own writes reach (scope.reached)."""
    if not definitions(run.project):
        return
    with run.lock():
        scoped_stop(run, event)


def scoped_stop(run, event, warning=None):
    """Hold the session for the standing contracts its writes reach, and only those. Called with the run's lock."""
    if not definitions(run.project):
        send('Stop', None, warning)
        return
    written = session_writes(run.project, event.get('transcript_path'), event['cwd'], event.get('touched_files') or ())
    names = reached(run.project, list(load(run.project).values()), event.get('transcript_path'), event['cwd'],
                    written=written)
    if not names:
        news = monitor_news(run)
        notes = [line for line in (warning, '\n'.join(news) if news else None) if line]
        send('Stop', None, '\n'.join(notes) or None)
        return
    regression_stop(run, event.get('stop_hook_active', False), warning=warning, names=names,
                    digest=writes_digest(run.project, written))


def regression_stop(run, continuation, warning=None, names=None, digest=''):
    """Ask the session to check, then to repair, the contracts in `names`.

    The same failures with no new write by the session hold it once: when it was last held for exactly these
    failures and has written nothing since (`digest`), a repeat check or a new prompt lets it stop with one note.
    Whatever it could do about them it was told; holding it again only repeats that. A new write holds it again."""
    every = {path.stem for path in definitions(run.project)}
    names = every if names is None else names & every
    if not names:
        send('Stop', None, warning)
        return
    state = run.load(run.regression_file)
    if state.get('disarmed'):
        run.regression_file.unlink()
        return
    results = state.pop('results', {})
    if not continuation:
        state = {key: state[key] for key in ('held', 'released') if key in state}
        results = {}
    failing = sorted(name for name, status in results.items() if name in names and status != 'PASS')
    if names.issubset(results) and not failing:
        run.regression_file.unlink(missing_ok=True)
        return
    held = state.get('held') or {}
    if held.get('digest') == digest and held.get('failing') and (not results or failing == held['failing']):
        if state.get('released') != digest:
            state['released'] = digest
            run.save(state, run.regression_file)
            send('Stop', None, '\n'.join(line for line in (warning, (
                f'Still failing with no change since the session was held for them: {", ".join(held["failing"])}. '
                'Not holding it again; the contract monitor reports them.')) if line))
        return
    attempts = state.get('attempts', 0)
    stalls = 0 if results else state.get('stalls', -1) + 1
    if attempts >= MAX_BLOCKS or stalls >= MAX_STALLS:
        send('Stop', None, 'Contract regression check did not settle. Inspect the last check output.')
        return
    state.update(attempts=attempts + 1, stalls=stalls)
    if failing:
        state['held'] = {'digest': digest, 'failing': failing}
    run.save(state, run.regression_file)
    check = run.command('check', '--affected') if names == every else run.command('check', *sorted(names))
    instructions = ['Run the project contract checks:', check]
    if failing:
        instructions = [
            'Repair these failing contracts in the implementation:',
            *(f'{name} (.contracts/regressions/{name}.json)' for name in failing),
            'Keep the declared tests and run the project contract checks again:',
            check,
        ]
    send('Stop', '\n'.join(instructions), warning)


if __name__ == '__main__':
    try:
        handle(json.load(sys.stdin))
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f'drive-contract hook: {error}', file=sys.stderr)
