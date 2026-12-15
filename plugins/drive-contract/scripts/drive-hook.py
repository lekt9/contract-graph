#!/usr/bin/env python3
"""Deliver contract signals to the arming agent session."""

import hashlib
import json
import os
from pathlib import Path
import sys

from drive_session import Run, SATISFIED, node, rows, wave_lines, next_step
from regressions import declaration_files, load, standing_names
from scope import reached, session_writes, writes_digest

PLUGIN_SCRIPTS = Path(__file__).resolve().parent
MAX_BLOCKS = 40
MAX_STALLS = 2
CODEX = '--codex' in sys.argv[1:]
stop_messages = []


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
    if CODEX and event == 'Stop':
        stop_messages.append(output)
        return
    if output:
        print(json.dumps(output))


def codex_stop(event):
    from codex_writes import projects
    start = Path(event['cwd']).resolve()
    relocated = set()
    for project, written in projects(start, event, relocated=relocated).items():
        try:
            handle(dict(event, cwd=str(project), written=written, relocated=relocated if project == start else set()))
        except (KeyError, OSError, TypeError, ValueError) as error:
            send('Stop', None, f'Cannot evaluate contracts in {project}: {error}')
    combined = {}
    for key in ('reason', 'systemMessage'):
        values = [message[key] for message in stop_messages if key in message]
        if values:
            combined[key] = '\n'.join(values)
    if 'reason' in combined:
        combined['decision'] = 'block'
    if combined:
        print(json.dumps(combined))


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
    return [one_line(run, found)]


def one_line(run, found):
    """The monitor's failures as one short line: how many, a few names, a shared cause, the command for detail."""
    names = sorted(found)
    shown = ', '.join(f'{name}: {found[name]["status"]}' for name in names[:2])
    more = f' (+{len(names) - 2} more)' if len(names) > 2 else ''
    systemic = [name for name in names if found[name].get('systemic')]
    shared = f'; {len(systemic)} share one cause: {found[systemic[0]]["systemic"]}' if systemic else ''
    return (f'Contract monitor: {len(names)} standing contract(s) failing, none held on this session: '
            f'{shown}{more}{shared}. Detail: python3 {PLUGIN_SCRIPTS / "contract.py"} --project {run.project} '
            'service status')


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
                scoped_stop(run, event)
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
        from regressions import source_path
        contracts = load(project)
        paths = ', '.join(dict.fromkeys(
            str(source_path(project, contracts[name]).relative_to(project)) if name in contracts
            else f'.contracts/regressions/{name}.json' for name in candidates))
        send('UserPromptSubmit', f'Standing contracts that may apply to this prompt: {paths}\n'
             'Read these guarantees before editing. The Stop hook asks for checks only of contracts whose files you '
             'write, never of one on outside state.')


def check_regressions(run, event, continuation=None):
    """A session that armed no drive is held only for the contracts its own writes reach (scope.reached)."""
    if not declaration_files(run.project):
        return
    with run.lock():
        scoped_stop(run, event)


def scoped_stop(run, event, warning=None):
    """Hold the session for the standing contracts its writes reach, and only those. Called with the run's lock."""
    if not declaration_files(run.project):
        send('Stop', None, warning)
        return
    written = event['written'] if CODEX else session_writes(
        run.project, event.get('transcript_path'), event['cwd'], event.get('touched_files') or ())
    if CODEX:
        state = run.load(run.regression_file)
        prior = set(state.get('written', ()))
        if prior.intersection(event['relocated']):
            prior.difference_update(event['relocated'])
            state['written'] = sorted(prior)
            run.save(state, run.regression_file)
        written.update(prior)
    contracts = load(run.project)
    names = reached(run.project, list(contracts.values()), event.get('transcript_path'), event['cwd'],
                    written=written)
    if not names:
        news = monitor_news(run)
        notes = [line for line in (warning, '\n'.join(news) if news else None) if line]
        send('Stop', None, '\n'.join(notes) or None)
        return
    regression_stop(run, event.get('stop_hook_active', False), contracts, names, written, warning)


def regression_stop(run, continuation, contracts, names, written, warning):
    """Ask the session to check, then to repair, the contracts in `names`.

    The same failures with no new write by the session hold it once: when it was last held for exactly these
    failures and has written nothing since (`digest`), a repeat check or a new prompt lets it stop with one note.
    Whatever it could do about them it was told; holding it again only repeats that. A new write holds it again."""
    every = set(contracts)
    digest = writes_digest(run.project, written)
    state = run.load(run.regression_file)
    if state.get('disarmed'):
        run.regression_file.unlink()
        return
    if CODEX:
        from stop_receipts import fingerprints, pending
        state['written'] = sorted(written)
        current = fingerprints(run, contracts, names)
        full = names == every
        names = pending(state, names, current)
        digest = hashlib.sha256(json.dumps([digest, current], sort_keys=True).encode()).hexdigest()
        if not names:
            settled = {key: state[key] for key in ('settled', 'runner', 'written')}
            if settled != run.load(run.regression_file):
                run.save(settled, run.regression_file)
            send('Stop', None, warning)
            return
        if full:
            names = every
            state['requested'] = sorted(every)
    results = state.pop('results', {})
    if not continuation:
        state = {key: state[key] for key in ('held', 'released', 'settled', 'requested', 'runner', 'written')
                 if key in state}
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
        event = json.load(sys.stdin)
        if CODEX and event['hook_event_name'] == 'Stop':
            codex_stop(event)
        else:
            handle(event)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f'drive-contract hook: {error}', file=sys.stderr)
