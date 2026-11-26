"""Dispatch project events to standing checks and start bounded Codex repair."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4

from check_plan import changes, input_files, make_plan
import regressions
import repair as repair_runner


FILES_CHANGED = 'files.changed'
DELIVERY_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}')


@contextmanager
def monitor_lock(project, name, *, exclusive=False):
    if not project.is_dir():
        raise ValueError(f'Expected a project directory: {project}')
    directory = project / '.contract-runs'
    lock_path = directory / f'{name}.lock'
    if directory.is_symlink() or lock_path.is_symlink():
        raise ValueError(f'Monitor state must be local to the project: {lock_path}')
    directory.mkdir(mode=0o700, exist_ok=True)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if exclusive else 0))
        except BlockingIOError as error:
            raise ValueError('A watcher is already running for this project') from error
        yield directory, lock.fileno()


def read_state(path):
    if path.is_symlink():
        raise ValueError(f'Monitor state must be a regular project file: {path}')
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f'Expected a JSON object in {path}')
    return data


def write_state(path, data):
    if path.is_symlink():
        raise ValueError(f'Monitor state must be a regular project file: {path}')
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as target:
        json.dump(data, target, indent=2)
        target.write('\n')
    Path(target.name).replace(path)


def affected_checks(contracts, seeds):
    downstream = set(seeds)
    for contract in regressions.order(contracts):
        if downstream.intersection(contract.prerequisites):
            downstream.add(contract.name)
    return regressions.order(contracts, sorted(downstream)) if downstream else ()


def check_selection(project, contracts):
    plan = make_plan(project, contracts, {}, affected=False)
    return regressions.check(project, plan, whole_workspace=False)


def run_repair(project, path, receipt, lock_fd):
    job = repair_runner.RepairWorkspace(project, path.stem)
    state = receipt['repair']
    print(f'Repair job {path.stem} in {job.candidate}', flush=True)
    if state['state'] == 'preparing':
        if 'base' not in state:
            state.update(base=job.pin_base(), worktree=str(job.candidate), attempts=0)
            write_state(path, receipt)
        with job.verification_checkout(state['base']) as baseline:
            selection = regressions.order(regressions.load(baseline), receipt['checks'])
            if {contract.name: regressions.definition_digest(contract) for contract in selection} != state['definitions']:
                raise ValueError('Contract definitions changed before the repair base was pinned')
            patterns = set()
            for contract in selection:
                if contract.verifier_inputs is None:
                    raise ValueError(f'Declare verifier inputs or an inline verifier for {contract.name}')
                patterns.update(contract.verifier_inputs)
            state['verifier_inputs'] = sorted(patterns)
            state['verifier_files'] = repair_runner.verifier_files(baseline, state['verifier_inputs'], strict=True)
            receipt['baseline'] = check_selection(baseline, selection)
        if receipt['baseline'] != receipt['results']:
            state.update(state='not-reproduced')
            return
        job.checkout(job.candidate, state['base'])
        state.update(state='ready')
        write_state(path, receipt)

    if state['state'] in {'ready', 'running'}:
        state.update(state='running', attempts=state['attempts'] + 1)
        write_state(path, receipt)
        worker = repair_runner.launch(job.candidate, path, state['contracts'], lock_fd)
        if worker['state'] == 'launch-failed':
            state.update(state='launch-failed', worker=worker)
            return
        state.update(state='snapshotting', worker=worker)
        write_state(path, receipt)

    if state['state'] == 'snapshotting':
        state.update(state='verifying', candidate=job.snapshot(job.candidate, state['base']))
        write_state(path, receipt)

    if state['state'] == 'verifying':
        with job.verification_checkout(state['candidate']) as verification:
            files = repair_runner.verifier_files(verification, state['verifier_inputs'])
            changed = changes(state['verifier_files'], files)
            if changed:
                state.update(state='verifier-changed', changed_verifier_paths=changed)
                print(f'Repair changed pinned verifier files: {", ".join(changed)}', flush=True)
                return
            if not job.diff(state['base'], state['candidate']):
                state.update(state='no-patch')
                return
            selection = regressions.order(regressions.load(verification), receipt['checks'])
            receipt['recheck'] = check_selection(verification, selection)
            state['verification_worktree'] = str(verification)
            if repair_runner.verifier_files(verification, state['verifier_inputs']) != files:
                raise ValueError('Pinned verifier files changed during the recheck')
        verdict = 'verified' if all(status == 'PASS' for status in receipt['recheck'].values()) else 'failed-verification'
        state.update(state=verdict)
        write_state(path, receipt)

    if state['state'] == 'verified':
        state['patch'] = job.save_patch(job.diff(state['base'], state['candidate']))
        print(f"Verified repair patch {state['patch']}", flush=True)


def settle_repair(project, path, receipt, lock_fd, incidents_path, incidents):
    state = receipt['repair']
    incidents.update(dict.fromkeys(state['contracts'], receipt['delivery']))
    write_state(incidents_path, incidents)
    try:
        run_repair(project, path, receipt, lock_fd)
    except (OSError, ValueError) as error:
        state.update(state='verification-error')
        receipt['recheck_error'] = str(error)
        print(f'Cannot verify repair: {error}', file=sys.stderr, flush=True)
    if state['state'] in {'launch-failed', 'verification-error'}:
        for name in state['contracts']:
            incidents.pop(name, None)
    print(f"Repair {state['state']}. Receipt {path}", flush=True)
    exit_code = 2 if 'recheck_error' in receipt else int(state['state'] != 'verified')
    receipt.update(state='completed', exit=exit_code)
    write_state(incidents_path, incidents)
    write_state(path, receipt)
    return exit_code


def run_event(project, topic, *, delivery=None, repair=False, file_changes=None):
    if not regressions.EVENT_PATTERN.fullmatch(topic):
        raise ValueError('Use an event topic such as schema.updated')
    if delivery is not None and not DELIVERY_ID.fullmatch(delivery):
        raise ValueError('Use a delivery ID of up to 160 letters, numbers, dots, dashes, colons or underscores')
    delivery = delivery or str(uuid4())
    event_key = hashlib.sha256(f'{topic}\0{delivery}'.encode()).hexdigest()

    with monitor_lock(project, 'event-monitor') as (directory, lock_fd):
        receipts = directory / 'events'
        if receipts.is_symlink():
            raise ValueError(f'Event receipts must be local to the project: {receipts}')
        receipts.mkdir(mode=0o700, exist_ok=True)
        path = receipts / f'{event_key}.json'
        prior = read_state(path)
        if prior.get('state') == 'completed':
            print(f'Already processed {topic} delivery {delivery}. Receipt {path}', flush=True)
            return prior['exit']

        incidents_path = directory / 'repair-incidents.json'
        incidents = read_state(incidents_path) if repair else {}
        if prior.get('state') == 'repairing':
            if not repair:
                print(f'Redeliver {topic} with --id {delivery} --repair to resume. Receipt {path}', flush=True)
                return 1
            if prior['repair']['state'] not in {'interrupted', 'started'}:
                print(f'Resuming {topic} delivery {delivery}. Receipt {path}', flush=True)
                return settle_repair(project, path, prior, lock_fd, incidents_path, incidents)
            # Legacy in-place jobs have no isolated state to resume.
            for name in prior['repair']['contracts']:
                if incidents.get(name) == delivery:
                    incidents.pop(name)

        contracts = regressions.load(project)
        if file_changes is None:
            file_changes = prior.get('changed_inputs')
        if file_changes is None:
            seeds = [contract.name for contract in contracts.values() if topic in contract.on]
        else:
            seeds = sorted(contracts.keys() & file_changes.keys())
        selection = affected_checks(contracts, seeds)
        receipt = {
            'topic': topic, 'delivery': delivery,
            'started': prior.get('started') or datetime.now(timezone.utc).isoformat(),
            'state': 'checking', 'targets': seeds,
            'checks': [contract.name for contract in selection],
        }
        if file_changes is not None:
            receipt['changed_inputs'] = file_changes
        write_state(path, receipt)
        print(f'Event {topic} delivery {delivery} matched {", ".join(seeds) or "no contracts"}. Receipt {path}', flush=True)

        if repair:
            history = regressions.read_check_history(project)
            incidents = {name: value for name, value in incidents.items()
                         if name in contracts and history.get(name, {}).get('status') != 'PASS'}
        results = check_selection(project, selection) if selection else {}
        receipt['results'] = results
        for name, status in results.items():
            if status == 'PASS':
                incidents.pop(name, None)
        failures = [name for name, status in results.items() if status == 'FAIL']
        new = [name for name in failures if name not in incidents]
        if repair and new:
            receipt.update(state='repairing', repair={
                'state': 'preparing',
                'contracts': new,
                'definitions': {contract.name: regressions.definition_digest(contract) for contract in selection},
            })
            write_state(path, receipt)
            return settle_repair(project, path, receipt, lock_fd, incidents_path, incidents)
        if repair:
            if failures:
                receipt['repair'] = {'state': 'already-attempted', 'contracts': failures}
            write_state(incidents_path, incidents)
        exit_code = int(any(status != 'PASS' for status in results.values()))
        receipt.update(state='completed', exit=exit_code)
        write_state(path, receipt)
        return exit_code


def file_snapshot(project):
    contracts = regressions.load(project)
    regressions.order(contracts)
    snapshot = {}
    shared = {}
    for contract in contracts.values():
        if contract.inputs:
            files, _ = input_files(project, contract.inputs, shared)
            shared.update(files)
            files[regressions.definition_path(project, contract.name).relative_to(project).as_posix()] = (
                regressions.definition_digest(contract)
            )
            snapshot[contract.name] = files
    return snapshot


def watch_files(project, *, interval, repair=False):
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError('Poll interval must be a finite number greater than zero')
    with monitor_lock(project, 'file-watch', exclusive=True):
        previous = file_snapshot(project)
        print(f'Watching {len(previous)} contracts with declared inputs in {project}', flush=True)
        last_error = None
        try:
            while True:
                time.sleep(interval)
                try:
                    current = file_snapshot(project)
                    changed = {name: paths for name, files in current.items()
                               if (paths := changes(previous.get(name, {}), files))}
                    if changed:
                        run_event(project, FILES_CHANGED, repair=repair, file_changes=changed)
                except (OSError, RuntimeError, ValueError) as error:
                    if str(error) != last_error:
                        print(f'Watcher could not process a change: {error}', file=sys.stderr, flush=True)
                    last_error = str(error)
                else:
                    last_error = None
                    previous = current
        except KeyboardInterrupt:
            return 0
