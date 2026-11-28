"""Keep a project's monitor running outside any agent session (macOS launchd).

`service install` writes two user launch agents for one project and loads them:

- a watcher that stays alive (`watch --settle`), which checks a contract after its declared inputs change;
- a timer (`tick`) that delivers `contract.tick` every N seconds, for contracts that watch outside state (CI, open pull
  requests) and so have no inputs: they subscribe with `"on": ["contract.tick"]`.

Both log to `.contract-runs/service/` in the project, and both run without --repair unless asked: a repair starts an
agent unattended. `service status` reads launchd and the latest receipts; `service remove` unloads and deletes both.
"""

import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

SCRIPT = Path(__file__).resolve().with_name('contract.py')
AGENTS = Path.home() / 'Library/LaunchAgents'
LABEL = 'ai.contract-graph'
# Tools the contract tests call (gh, cargo, git, python3) live here on this kind of machine. launchd starts jobs
# with a bare PATH, so the jobs carry one.
SEARCH_PATH = ['~/.cargo/bin', '~/.local/bin', '~/.bun/bin', '/opt/homebrew/bin', '/usr/local/bin',
               '/usr/bin', '/bin', '/usr/sbin', '/sbin']


def labels(project):
    slug = re.sub(r'[^a-z0-9]+', '-', project.name.lower()).strip('-') or 'project'
    digest = hashlib.sha256(str(project).encode()).hexdigest()[:8]
    return {kind: f'{LABEL}.{kind}.{slug}-{digest}' for kind in ('watch', 'tick')}


def job(project, label, arguments, logs, **extra):
    path = ':'.join(os.path.expanduser(entry) for entry in SEARCH_PATH)
    return {
        'Label': label,
        'ProgramArguments': [sys.executable, '-B', str(SCRIPT), '--project', str(project), *arguments],
        'WorkingDirectory': str(project),
        'EnvironmentVariables': {'PATH': path, 'HOME': str(Path.home()), 'PYTHONUNBUFFERED': '1'},
        'StandardOutPath': str(logs / f'{label.split(".")[2]}.log'),
        'StandardErrorPath': str(logs / f'{label.split(".")[2]}.log'),
        'ProcessType': 'Background',
        'LowPriorityIO': True,
        'Nice': 10,
        **extra,
    }


def plan(project, *, settle, tick_every, repair):
    logs = project / '.contract-runs/service'
    names = labels(project)
    repairing = ['--repair'] if repair else []
    jobs = {names['watch']: job(project, names['watch'], ['watch', '--settle', f'{settle:g}', *repairing], logs,
                                RunAtLoad=True, KeepAlive=True, ThrottleInterval=30)}
    if tick_every:
        jobs[names['tick']] = job(project, names['tick'], ['tick', '--every', f'{tick_every:g}', *repairing], logs,
                                  RunAtLoad=True, StartInterval=int(tick_every))
    return logs, jobs


def launchctl(*arguments):
    return subprocess.run(['launchctl', *arguments], capture_output=True, text=True)


def domain():
    return f'gui/{os.getuid()}'


def install(project, *, settle=30.0, tick_every=600.0, repair=False, dry_run=False):
    if sys.platform != 'darwin':
        raise ValueError('service install writes launchd agents (macOS). Elsewhere run `watch --settle` and '
                         '`tick --every` under your own supervisor.')
    logs, jobs = plan(project, settle=settle, tick_every=tick_every, repair=repair)
    if dry_run:
        for label, data in jobs.items():
            print(f'# {AGENTS / (label + ".plist")}')
            print(plistlib.dumps(data).decode())
        return 0
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    AGENTS.mkdir(parents=True, exist_ok=True)
    stale = set(labels(project).values()) - set(jobs)
    for label in stale:
        unload(label)
    for label, data in jobs.items():
        path = AGENTS / f'{label}.plist'
        unload(label)
        path.write_bytes(plistlib.dumps(data))
        loaded = launchctl('bootstrap', domain(), str(path))
        if loaded.returncode != 0:
            raise ValueError(f'launchctl could not load {label}: {loaded.stderr.strip() or loaded.stdout.strip()}')
        print(f'loaded {label} ({path})')
    print(f'logs: {logs}')
    return 0


def unload(label):
    launchctl('bootout', f'{domain()}/{label}')
    path = AGENTS / f'{label}.plist'
    return path


def remove(project):
    for label in labels(project).values():
        path = unload(label)
        if path.exists():
            path.unlink()
            print(f'removed {label}')
    return 0


def status(project):
    from monitor import unresolved
    for kind, label in labels(project).items():
        shown = launchctl('print', f'{domain()}/{label}')
        if shown.returncode != 0:
            print(f'{kind}: not loaded')
            continue
        fields = dict(re.findall(r'^\s*(state|pid|last exit code|runs) = (.+)$', shown.stdout, re.M))
        print(f'{kind}: {fields.get("state", "?")}' + ''.join(
            f', {key} {fields[key]}' for key in ('pid', 'runs', 'last exit code') if key in fields))
    open_failures = unresolved(project)
    if not open_failures:
        print('monitor: no failing contract in its latest receipts')
    for name, finding in sorted(open_failures.items()):
        print(f'{finding["status"]} {name} ({finding["topic"]} at {finding["finished"]}) {finding["receipt"]}'
              + (f' patch {finding["patch"]}' if finding.get('patch') else ''))
    return int(bool(open_failures))
