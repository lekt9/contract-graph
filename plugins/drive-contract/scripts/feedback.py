"""Connect a deployed journey probe to durable repair and recovery evidence."""

from datetime import datetime
import hashlib
import json
import re
import subprocess

import daemon
from monitor import DELIVERY_ID, monitor_lock, read_state, write_state
import regressions


REVISION = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')


def journey(project, name):
    if not regressions.NAME_PATTERN.fullmatch(name):
        raise ValueError('Expected a stable journey name')
    path = regressions.registry(project).parent / 'journeys.json'
    data = read_state(path).get(name)
    if not isinstance(data, dict) or set(data) - {'contract', 'topic', 'probe', 'confirmations'}:
        raise ValueError(f'Invalid or missing journey {name} in {path}')
    topic, target, argv = (data.get(key) for key in ('topic', 'contract', 'probe'))
    count = data.get('confirmations', 2)
    if not isinstance(topic, str) or not regressions.EVENT_PATTERN.fullmatch(topic):
        raise ValueError(f'{name} must identify a valid event topic')
    if not isinstance(target, str) or not regressions.NAME_PATTERN.fullmatch(target):
        raise ValueError(f'{name} must identify a standing contract')
    if (not isinstance(argv, list) or not argv or not argv[0]
            or any(not isinstance(arg, str) or '\0' in arg for arg in argv)):
        raise ValueError(f'{name} probe must be a command argv array')
    if type(count) is not int or count < 1:
        raise ValueError(f'{name} confirmations must be a positive integer')
    return topic, target, argv, count


def observation(project, argv):
    try:
        result = subprocess.run(argv, cwd=project, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=30, check=True)
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError('Journey probe failed to return an observation') from error
    if not isinstance(data, dict) or data.get('status') not in ('PASS', 'FAIL', 'UNKNOWN'):
        raise ValueError('Journey probe must report PASS, FAIL, or UNKNOWN')
    revision = data.get('revision')
    if revision is not None or data['status'] != 'UNKNOWN':
        if not isinstance(revision, str) or not REVISION.fullmatch(revision):
            raise ValueError('Journey probe must identify the actual deployed Git revision')
    return {'status': data['status'], 'revision': revision, 'observed_at': daemon.now()}


def state_path(directory, name):
    if not regressions.NAME_PATTERN.fullmatch(name):
        raise ValueError('Expected a stable journey name')
    directory = directory / 'journeys'
    if directory.is_symlink():
        raise ValueError('Journey state must stay inside the project')
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory / f'{name}.json'


def incident_id(name, delivery):
    return 'journey-' + hashlib.sha256(f'{name}\0{delivery}'.encode()).hexdigest()


def summarize_repair(project, incident):
    receipt = read_state(daemon.delivery_path(project, incident['topic'], incident['id']))
    attempts = list(receipt.get('repairs', {}).values())
    usage = [attempt.get('usage') for attempt in attempts]
    totals = {}
    for key in ('input_tokens', 'cached_input_tokens', 'output_tokens'):
        if usage and all(isinstance(item, dict) and type(item.get(key)) is int for item in usage):
            totals[key] = sum(item[key] for item in usage)
    repair_seconds = (seconds_between(receipt['started'], receipt['finished'])
                      if receipt.get('started') and receipt.get('finished') else None)
    return {'attempts': len(attempts), 'tokens': totals, 'daemon_state': receipt.get('state'),
            'seconds': repair_seconds, 'patch': receipt.get('patch'), 'cancelled': receipt.get('cancelled')}


def seconds_between(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def process(project, name, delivery, expected=None):
    topic, target, argv, confirmations = journey(project, name)
    if not DELIVERY_ID.fullmatch(delivery):
        raise ValueError('Expected a stable observation ID')
    if expected is not None:
        if (not REVISION.fullmatch(expected) or
                daemon.git(project, 'rev-parse', '--verify', f'{expected}^{{commit}}').decode().strip() != expected):
            raise ValueError('Expected a complete deployed Git revision')

    with monitor_lock(project, 'journey-' + name) as directory:
        path = state_path(directory, name)
        state = read_state(path) or {'name': name, 'incidents': [], 'observations': {}, 'streak': 0}
        incidents = state['incidents']
        active = incidents[-1] if incidents and incidents[-1]['state'] == 'open' else None
        if previous := state['observations'].get(delivery):
            if previous['expected'] != expected:
                raise ValueError('An observation ID cannot be reused for a different operation or revision')
            incident = next((item for item in incidents if item['id'] == previous['incident_id']), None)
            if expected is not None and previous['exit'] == 0 and incident:
                daemon.cancel_queued(project, incident['topic'], incident['id'])
                incident = dict(incident, repair=summarize_repair(project, incident))
            return {'observation': previous['observation'], 'incident': incident}, previous['exit']

        if expected is not None and not active:
            raise ValueError(f'{name} has no open incident')
        sample = observation(project, argv)
        status, revision = sample['status'], sample['revision']
        exit_code = 0
        if expected is not None:
            if status == 'PASS' and revision == expected:
                active.update(state='resolved', recovered=sample,
                              recovery_seconds=seconds_between(active['first_failure_at'], sample['observed_at']))
                state['streak'] = 0
            else:
                exit_code = 1
        elif not active:
            if status != 'FAIL':
                state['streak'] = 0
            else:
                if state.get('failing_revision') != revision or not state['streak']:
                    state.update(streak=0, failing_revision=revision, first_failure_at=sample['observed_at'])
                state['streak'] += 1
                if state['streak'] >= confirmations:
                    # Pin the revision actually observed in the affected environment.
                    # enqueue validates that the declared contract subscribes at that revision.
                    identifier = incident_id(name, delivery)
                    receipt = daemon.enqueue_event(project, topic, identifier, revision=revision, target=target)
                    active = {'id': identifier, 'state': 'open', 'contract': target, 'topic': topic,
                              'first_failure_at': state['first_failure_at'], 'opened': sample,
                              'repair_revision': receipt['revision'],
                              'recurs_from': incidents[-1]['id'] if incidents else None}
                    incidents.append(active)
        state['observations'][delivery] = {'expected': expected, 'observation': sample,
                                           'incident_id': active['id'] if active else None, 'exit': exit_code}
        write_state(path, state)
        if expected is not None and exit_code == 0:
            daemon.cancel_queued(project, active['topic'], active['id'])
            active = dict(active, repair=summarize_repair(project, active))
        return {'observation': sample, 'incident': active}, exit_code


def status(project, name):
    if not regressions.NAME_PATTERN.fullmatch(name):
        raise ValueError('Expected a stable journey name')
    with monitor_lock(project, 'journey-' + name) as directory:
        state = read_state(state_path(directory, name))
        incidents = [dict(item, repair=summarize_repair(project, item)) for item in state.get('incidents', [])]
        return {'name': name, 'streak': state.get('streak', 0), 'incidents': incidents}
