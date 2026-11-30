"""Tell the person when the set of failing contracts on outside state changes.

Contracts on outside state (CI, open pull requests, a release; see scope.on_outside_state) are the monitor's, not a
session's: no edit in a session moves them. So instead of reaching every session that starts, a change in which of
them fail reaches the person, once: after each monitor run, the failing set is compared with the one last delivered,
and a difference is sent.

The channel is a command: CONTRACT_NOTIFY_COMMAND when it is set (empty turns notifying off), else an executable
~/.contracts/notify. It is run as `<command> <title>` with the message on stdin; exit 0 means delivered. A message
that fails to send is not recorded, so the next run tries again. With no command, nothing is sent or recorded.
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import regressions
from scope import on_outside_state

STATE = 'notified.json'
LIMIT = 1900
SHOWN = 6


def command():
    """The notify command as an argument list, or None when notifying is off."""
    if 'CONTRACT_NOTIFY_COMMAND' in os.environ:
        words = shlex.split(os.environ['CONTRACT_NOTIFY_COMMAND'])
        return words or None
    default = Path.home() / '.contracts' / 'notify'
    return [str(default)] if default.is_file() and os.access(default, os.X_OK) else None


def _names(names):
    shown = ', '.join(names[:SHOWN])
    return shown + (f' (+{len(names) - SHOWN} more)' if len(names) > SHOWN else '')


def message(project, before, now, findings):
    """The title and body that say how the failing set moved from `before` to `now` (name -> status)."""
    failing = sorted(name for name in now if before.get(name) != now[name])
    passing = sorted(name for name in before if name not in now)
    still = sorted(name for name in now if name not in failing)
    lines = []
    if failing:
        lines.append('Now failing:')
        for name in failing:
            reason = (findings.get(name) or {}).get('line', '')
            lines.append(f'- {name}: {now[name]}' + (f': {reason[:160]}' if reason else ''))
    if passing:
        lines.append(f'Passing again: {_names(passing)}')
    if still:
        lines.append(f'Still failing: {len(still)} ({_names(still)})')
    if not now:
        lines.append('Every contract on outside state passes.')
    lines.append(f'Detail: {shlex.join([sys.executable, str(Path(__file__).with_name("contract.py")), "--project", str(project), "service", "status"])}')
    body = '\n'.join(lines)
    return f'{Path(project).name}: contracts changed', body[:LIMIT]


def notify_changes(project, findings):
    """Send what changed among the failing outside-state contracts since the last delivery. `findings` is
    monitor.unresolved(project). Returns True when a message was delivered, False when one failed, None otherwise."""
    argv = command()
    if argv is None:
        return None
    project = Path(project)
    contracts = regressions.load(project)
    now = {name: finding['status'] for name, finding in findings.items()
           if name in contracts and on_outside_state(contracts[name])}
    path = project / '.contract-runs' / STATE
    if path.is_symlink():
        raise ValueError(f'Notify state must be a regular project file: {path}')
    try:
        before = json.loads(path.read_text()).get('failing', {})
    except (OSError, ValueError, AttributeError):
        before = {}
    if now == before:
        return None
    title, body = message(project, before, now, findings)
    try:
        sent = subprocess.run([*argv, title], input=body, text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f'Notify failed: {error}', file=sys.stderr, flush=True)
        return False
    if sent.returncode != 0:
        print(f'Notify exited {sent.returncode}: {(sent.stderr or sent.stdout).strip()[-300:]}', file=sys.stderr,
              flush=True)
        return False
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.write_text(json.dumps({'failing': now}, indent=2) + '\n')
    print(f'Notified: {title}', flush=True)
    return True
