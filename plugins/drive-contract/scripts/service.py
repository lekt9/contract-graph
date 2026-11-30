"""Keep a project's monitor running outside any agent session (macOS launchd).

`service install` writes two user launch agents for one project and loads them:

- a watcher that stays alive (`watch --settle`), which checks a contract after its declared inputs change;
- a timer (`tick`) that delivers `contract.tick` every N seconds, for contracts that watch outside state (CI, open pull
  requests) and so have no inputs: they subscribe with `"on": ["contract.tick"]`.

Both log to `.contract-runs/service/` in the project, and both run without --repair unless asked: a repair starts an
agent unattended. `service status` reads launchd and the latest receipts; `service remove` unloads and deletes both.

The jobs must outlive the copy of the plugin they were installed from. A plugin manager owns its installed copies and
deletes the old one on an upgrade (Codex's `plugin add` does), which left jobs pointing at nothing. So a service
installed from such a copy runs from a kept runtime: the plugin is copied once per version to
~/.contracts/runtime/drive-contract-<version>/, which no plugin manager touches. One installed from a git checkout
runs the checkout itself, since that copy is its owner's and changes as they work. `service status` names a job
whose script is gone, or that runs another version than this one.
"""

import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve().with_name('contract.py')
PLUGIN = SCRIPT.parents[1]
AGENTS = Path(os.environ.get('CONTRACT_LAUNCH_AGENTS') or Path.home() / 'Library/LaunchAgents')
RUNTIME_HOME = Path(os.environ.get('CONTRACT_RUNTIME_HOME') or Path.home() / '.contracts/runtime')
LABEL = 'ai.contract-graph'
# Tools the contract tests call (gh, cargo, git, python3) live here on this kind of machine. launchd starts jobs
# with a bare PATH, so the jobs carry one.
SEARCH_PATH = ['~/.cargo/bin', '~/.local/bin', '~/.bun/bin', '/opt/homebrew/bin', '/usr/local/bin',
               '/usr/bin', '/bin', '/usr/sbin', '/sbin']


def version(plugin=PLUGIN):
    for manifest in ('.claude-plugin/plugin.json', '.codex-plugin/plugin.json', '.antigravity-plugin/plugin.json'):
        try:
            return str(json.loads((plugin / manifest).read_text())['version'])
        except (OSError, ValueError, KeyError):
            continue
    return 'unversioned'


def in_checkout(path):
    return any((parent / '.git').exists() for parent in (path, *path.parents))


def kept_script(*, copy=False):
    """The contract.py the jobs run: this one in a git checkout, else the kept runtime copy of this version (made
    when `copy` is true)."""
    if in_checkout(PLUGIN):
        return SCRIPT
    kept = RUNTIME_HOME / f'drive-contract-{version()}'
    if copy and not (kept / 'scripts/contract.py').is_file():
        RUNTIME_HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = Path(tempfile.mkdtemp(prefix=f'.{kept.name}-', dir=RUNTIME_HOME))
        shutil.copytree(PLUGIN, staging / 'plugin', ignore=shutil.ignore_patterns('__pycache__'))
        try:
            (staging / 'plugin').rename(kept)
        except OSError:
            if not (kept / 'scripts/contract.py').is_file():
                raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return kept / 'scripts/contract.py'


def labels(project):
    slug = re.sub(r'[^a-z0-9]+', '-', project.name.lower()).strip('-') or 'project'
    digest = hashlib.sha256(str(project).encode()).hexdigest()[:8]
    return {kind: f'{LABEL}.{kind}.{slug}-{digest}' for kind in ('watch', 'tick')}


def job(project, label, arguments, logs, script, **extra):
    path = ':'.join(os.path.expanduser(entry) for entry in SEARCH_PATH)
    return {
        'Label': label,
        'ProgramArguments': [sys.executable, '-B', str(script), '--project', str(project), *arguments],
        'WorkingDirectory': str(project),
        'EnvironmentVariables': {'PATH': path, 'HOME': str(Path.home()), 'PYTHONUNBUFFERED': '1'},
        'StandardOutPath': str(logs / f'{label.split(".")[2]}.log'),
        'StandardErrorPath': str(logs / f'{label.split(".")[2]}.log'),
        'ProcessType': 'Background',
        'LowPriorityIO': True,
        'Nice': 10,
        **extra,
    }


def plan(project, *, settle, tick_every, repair, copy=False):
    logs = project / '.contract-runs/service'
    names = labels(project)
    script = kept_script(copy=copy)
    repairing = ['--repair'] if repair else []
    jobs = {names['watch']: job(project, names['watch'], ['watch', '--settle', f'{settle:g}', *repairing], logs,
                                script, RunAtLoad=True, KeepAlive=True, ThrottleInterval=30)}
    if tick_every:
        jobs[names['tick']] = job(project, names['tick'], ['tick', '--every', f'{tick_every:g}', *repairing], logs,
                                  script, RunAtLoad=True, StartInterval=int(tick_every))
    return logs, jobs


def launchctl(*arguments):
    return subprocess.run(['launchctl', *arguments], capture_output=True, text=True)


def domain():
    return f'gui/{os.getuid()}'


def install(project, *, settle=30.0, tick_every=600.0, repair=False, dry_run=False):
    if sys.platform != 'darwin':
        raise ValueError('service install writes launchd agents (macOS). Elsewhere run `watch --settle` and '
                         '`tick --every` under your own supervisor.')
    logs, jobs = plan(project, settle=settle, tick_every=tick_every, repair=repair, copy=not dry_run)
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


def job_script(label):
    """The contract.py a written job runs, from its plist, or None when there is no readable plist."""
    try:
        arguments = plistlib.loads((AGENTS / f'{label}.plist').read_bytes()).get('ProgramArguments') or []
    except (OSError, ValueError):
        return None
    return next((Path(word) for word in arguments if str(word).endswith('contract.py')), None)


def script_note(kind, label):
    script = job_script(label)
    if script is None:
        return None
    if not script.is_file():
        return f'{kind} runs {script}, which is gone: run service install again'
    theirs = version(script.parents[1])
    if theirs != version():
        return f'{kind} runs drive-contract {theirs} ({script}); this is {version()}: run service install to update'
    return None


def status(project):
    from monitor import unresolved
    for kind, label in labels(project).items():
        note = script_note(kind, label)
        if note:
            print(note)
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
