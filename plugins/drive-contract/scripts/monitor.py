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
MAX_ATTEMPTS = 3
MEMORY_FILE = 'verified-repairs.json'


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


def check_selection(project, contracts, outputs=None, assume=None):
    plan = make_plan(project, contracts, {}, affected=False)
    return regressions.check(project, plan, whole_workspace=False, outputs=outputs, assume=assume)


# Failure classes (from Pact's contract driver). An environmental failure is the world, not the code: the network, a
# service, credentials, the disk. It is reported, never repaired. A failure that passes on a retry is a flake.
ENVIRONMENTAL = re.compile(
    r'could not resolve host|name or service not known|nodename nor servname|temporary failure in name resolution'
    r'|no such host|connection (?:refused|reset|timed out)|econnrefused|econnreset|etimedout|enotfound'
    r'|network is unreachable|operation timed out|timed out after|rate limit|too many requests|http (?:error )?5\d\d'
    r'|\b50[234]\b (?:bad gateway|service unavailable|gateway time-?out)|no space left on device|too many open files'
    r'|authentication (?:failed|required)|gh auth login|401 unauthorized|bad credentials'
    r'|resource temporarily unavailable', re.I)
SIGNATURE_NOISE = re.compile(r'0x[0-9a-f]+|[0-9a-f]{7,}|\d+(?:\.\d+)?|/[^\s:\'"]+')


def flake_retries():
    try:
        return max(0, int(os.environ.get('CONTRACT_FLAKE_RETRIES', '1')))
    except ValueError:
        return 1


def circuit_threshold():
    try:
        return max(2, int(os.environ.get('CONTRACT_CIRCUIT_BREAKER', '3')))
    except ValueError:
        return 3


def evidence_lines(output):
    """The test's own last lines: the runner's CHECK/PASS/FAIL label lines are left out."""
    lines = [line.strip() for line in (output or '').splitlines() if line.strip()]
    return [line for line in lines if not re.match(r'(CHECK|PASS|FAIL|BLOCKED|REUSED) \S+ ', line)][-6:]


def classify(output):
    return 'environmental' if ENVIRONMENTAL.search('\n'.join(evidence_lines(output))) else 'deterministic'


def signature(output):
    shape = '\n'.join(SIGNATURE_NOISE.sub('#', line.lower()) for line in evidence_lines(output))
    return hashlib.sha256(shape.encode()).hexdigest()[:12]


def failure_report(results, outputs, threshold):
    """Each failure's class and signature, and a systemic finding when `threshold` or more share one cause."""
    failures = {}
    for name, status in results.items():
        if status == 'FAIL':
            lines = evidence_lines(outputs.get(name, ''))
            failures[name] = {'class': classify(outputs.get(name, '')), 'signature': signature(outputs.get(name, '')),
                              'line': lines[-1][:200] if lines else ''}
    groups = {}
    for name, failure in failures.items():
        groups.setdefault(failure['signature'], []).append(name)
    environmental = sorted(name for name, failure in failures.items() if failure['class'] == 'environmental')
    systemic = None
    largest = max(groups.values(), key=len, default=[])
    if len(largest) >= threshold:
        first = failures[largest[0]]
        systemic = {'cause': 'same failure', 'signature': first['signature'], 'contracts': sorted(largest),
                    'line': first['line']}
    elif len(environmental) >= threshold:
        systemic = {'cause': 'environment', 'contracts': environmental, 'line': failures[environmental[0]]['line']}
    return failures, systemic


def repair_memory(path):
    try:
        return read_state(path)
    except (OSError, ValueError) as error:
        print(f'Repair memory unavailable: {error}', file=sys.stderr, flush=True)
        return {}


def prepare_repair(job, path, receipt):
    state = receipt['repair']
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

    failures = [contract for contract in selection if receipt['baseline'][contract.name] == 'FAIL']
    state['review_contracts'] = [contract.name for contract in selection if contract.repair == 'review']
    state['commands'] = list(dict.fromkeys(contract.repair for contract in failures
                                           if isinstance(contract.repair, tuple)))
    state['methods'] = ['agent']
    if state['commands']:
        state['methods'].insert(0, 'command')
    if failures and all(contract.repair == 'recall' for contract in failures):
        key = job.recall_key(state['base'], receipt['baseline'], state['verifier_files'])
        state['recall_key'] = key
        entry = repair_memory(job.directory.parent.parent / MEMORY_FILE).get(key)
        if isinstance(entry, dict):
            state['recalled'] = entry
            state['methods'].insert(0, 'recall')
    state.update(state='resetting', method=state['methods'].pop(0))
    write_state(path, receipt)


def start_candidate(job, path, receipt, lock_fd):
    state = receipt['repair']
    method = state.setdefault('method', 'agent')
    if state['state'] == 'resetting':
        job.checkout(job.candidate, state['base'])
        state.update(state='ready')
        write_state(path, receipt)

    if method == 'recall':
        # Reset an interrupted replay before retrying the same atomic patch.
        if state['state'] == 'running':
            job.checkout(job.candidate, state['base'])
        state.update(state='running')
        write_state(path, receipt)
        try:
            applied = job.apply_recalled(state['recalled'])
        except (OSError, ValueError):
            applied = False
        state.update(state='snapshotting' if applied else 'recall-unavailable')
        return

    if state['attempts'] >= MAX_ATTEMPTS:
        state.update(state='attempt-limit')
        return
    # Only the agent resumes partial edits. An interrupted command starts clean.
    if method == 'command' and state['state'] == 'running':
        job.checkout(job.candidate, state['base'])
    state.update(state='running', attempts=state['attempts'] + 1)
    if method == 'agent':
        state['model_calls'] = state.get('model_calls', 0) + 1
    write_state(path, receipt)
    if method == 'command':
        for command in state['commands']:
            print(f'Repair command {command[0]}', flush=True)
            result = repair_runner.run_process(job.candidate, command, lock_fd)
            state['command_result'] = result
            if result != {'state': 'exited', 'exit': 0}:
                state.update(state='command-failed')
                return
        state.update(state='snapshotting')
    else:
        worker = repair_runner.launch(job.candidate, path, state['contracts'], lock_fd)
        state.update(state='launch-failed' if worker['state'] == 'launch-failed' else 'snapshotting',
                     worker=worker)


def verify_candidate(job, path, receipt):
    state = receipt['repair']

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
        review = [name for name in state.get('review_contracts', ()) if receipt['recheck'][name] == 'FAIL']
        if review:
            verdict = 'review-required'
            state['review'] = review
        state.update(state=verdict)
        write_state(path, receipt)


def run_repair(project, path, receipt, lock_fd):
    job = repair_runner.RepairWorkspace(project, path.stem)
    state = receipt['repair']
    print(f'Repair job {path.stem} in {job.candidate}', flush=True)
    if state['state'] == 'preparing':
        prepare_repair(job, path, receipt)

    while True:
        if state['state'] in {'resetting', 'ready', 'running'}:
            start_candidate(job, path, receipt, lock_fd)
            write_state(path, receipt)
        if state['state'] in {'snapshotting', 'verifying'}:
            verify_candidate(job, path, receipt)
        if (state['state'] not in {'recall-unavailable', 'command-failed', 'no-patch', 'failed-verification'}
                or not state.get('methods')):
            break
        record = {key: state.pop(key) for key in ('method', 'state', 'candidate', 'command_result') if key in state}
        if 'recheck' in receipt:
            record['recheck'] = receipt.pop('recheck')
        state.setdefault('history', []).append(record)
        state.update(state='resetting', method=state['methods'].pop(0))
        write_state(path, receipt)

    if state['state'] == 'verified':
        diff = job.diff(state['base'], state['candidate'])
        state['patch'] = job.save_patch(diff)
        if 'recall_key' in state and state.get('method') != 'recall':
            memory_path = project / '.contract-runs' / MEMORY_FILE
            memory = repair_memory(memory_path)
            memory[state['recall_key']] = {'event': path.stem, 'digest': hashlib.sha256(diff).hexdigest()}
            try:
                write_state(memory_path, memory)
            except (OSError, ValueError) as error:
                print(f'Could not record verified repair: {error}', file=sys.stderr, flush=True)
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
    receipt.update(state='completed', exit=exit_code, finished=datetime.now(timezone.utc).isoformat())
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
        outputs = {}
        results = check_selection(project, selection, outputs) if selection else {}
        flakes = []
        for _ in range(flake_retries()):
            failed = [name for name, status in results.items() if status == 'FAIL']
            if not failed:
                break
            print(f'Retrying {", ".join(failed)} once before counting the failure', flush=True)
            again = {}
            only = tuple(contract for contract in regressions.order(contracts, failed) if contract.name in failed)
            retried = check_selection(project, only, again, assume=results)
            for name in failed:
                if retried.get(name) == 'PASS':
                    results[name] = 'PASS'
                    flakes.append(name)
                else:
                    outputs[name] = again.get(name, outputs.get(name, ''))
        failure_info, systemic = failure_report(results, outputs, circuit_threshold())
        receipt['results'] = results
        if flakes:
            receipt['flakes'] = sorted(flakes)
        if failure_info:
            receipt['failures'] = failure_info
        if systemic:
            receipt['systemic'] = systemic
            print(f'Systemic: {len(systemic["contracts"])} contracts fail with one cause ({systemic["cause"]}): '
                  f'{systemic["line"]}', flush=True)
        for name, status in results.items():
            if status == 'PASS':
                incidents.pop(name, None)
        failures = [name for name, status in results.items() if status == 'FAIL']
        # The environment and a shared cause are reported, never repaired: no patch fixes a DNS outage.
        held = set(systemic['contracts'] if systemic else ()) | {
            name for name, failure in failure_info.items() if failure['class'] == 'environmental'}
        new = [name for name in failures if name not in incidents and name not in held]
        review = [name for name in failures if contracts[name].repair == 'review']
        if repair and review:
            receipt['repair'] = {'state': 'review-required', 'contracts': review}
            print(f'Review required for {", ".join(review)}', flush=True)
        elif repair and new:
            receipt.update(state='repairing', repair={
                'state': 'preparing',
                'contracts': new,
                'definitions': {contract.name: regressions.definition_digest(contract) for contract in selection},
            })
            write_state(path, receipt)
            return settle_repair(project, path, receipt, lock_fd, incidents_path, incidents)
        if repair:
            if failures and 'repair' not in receipt:
                receipt['repair'] = ({'state': 'held', 'contracts': sorted(held & set(failures)),
                                      'reason': 'environmental or systemic failure'}
                                     if held & set(failures) else {'state': 'already-attempted', 'contracts': failures})
            write_state(incidents_path, incidents)
        exit_code = int(any(status != 'PASS' for status in results.values()))
        receipt.update(state='completed', exit=exit_code, finished=datetime.now(timezone.utc).isoformat())
        write_state(path, receipt)
    tell_the_person(project)
    return exit_code


def tell_the_person(project):
    """Ping the person when the failing set of outside-state contracts changed (notify.py). Never fails the run."""
    try:
        import notify
        notify.notify_changes(project, unresolved(project))
    except Exception as error:  # a broken channel must not break the monitor
        print(f'Notify skipped: {error}', file=sys.stderr, flush=True)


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


TICK = 'contract.tick'


def tick(project, *, every, repair=False, now=None):
    """Deliver the recurring `contract.tick` topic once per `every`-second window. The window names the delivery,
    so a timer that fires twice in one window (a wake from sleep, a manual run) checks once."""
    if not math.isfinite(every) or every < 60:
        raise ValueError('Tick every must be at least 60 seconds')
    window = int((time.time() if now is None else now) // every)
    return run_event(project, TICK, delivery=f'tick-{int(every)}-{window}', repair=repair)


def watch_files(project, *, interval, repair=False, settle=0.0):
    """Poll the declared inputs. A change is checked once the files have stayed the same for `settle` seconds, so a
    run of edits (an agent mid-task, a branch switch) starts one check rather than one per save."""
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError('Poll interval must be a finite number greater than zero')
    if not math.isfinite(settle) or settle < 0:
        raise ValueError('Settle time must be zero or more seconds')
    with monitor_lock(project, 'file-watch', exclusive=True):
        previous = file_snapshot(project)
        print(f'Watching {len(previous)} contracts with declared inputs in {project}'
              + (f', checking {settle:g}s after the last change' if settle else ''), flush=True)
        last_error = None
        pending = None
        quiet_since = None
        try:
            while True:
                time.sleep(interval)
                try:
                    current = file_snapshot(project)
                    if pending is not None and current != pending:
                        quiet_since = time.monotonic()
                    pending = current
                    changed = {name: paths for name, files in current.items()
                               if (paths := changes(previous.get(name, {}), files))}
                    if not changed:
                        quiet_since = None
                        continue
                    if quiet_since is None:
                        quiet_since = time.monotonic()
                    if time.monotonic() - quiet_since < settle:
                        continue
                    run_event(project, FILES_CHANGED, repair=repair, file_changes=changed)
                except (OSError, RuntimeError, ValueError) as error:
                    if str(error) != last_error:
                        print(f'Watcher could not process a change: {error}', file=sys.stderr, flush=True)
                    last_error = str(error)
                else:
                    last_error = None
                    previous = current
                    quiet_since = None
        except KeyboardInterrupt:
            return 0


def unresolved(project):
    """Contracts whose latest check did not pass, from the check history every check writes (a session's, the
    watcher's, a tick's), each with the latest event receipt that ran it and a verified patch when one is waiting."""
    project = Path(project)
    try:
        history = regressions.read_check_history(project)
        current = {path.stem for path in regressions.definitions(project)}
    except (OSError, ValueError):
        return {}
    failing = {name: entry for name, entry in history.items()
               if name in current and isinstance(entry, dict) and entry.get('status') not in (None, 'PASS')}
    if not failing:
        return {}
    receipts = {}
    directory = project / '.contract-runs/events'
    for path in sorted(directory.glob('*.json'), key=lambda item: item.stat().st_mtime) if directory.is_dir() else ():
        try:
            receipt = read_state(path)
        except (OSError, ValueError):
            continue
        for name in receipt.get('results', {}):
            receipts[name] = (path, receipt)
    found = {}
    for name, entry in failing.items():
        finding = {'status': entry['status'], 'finished': entry.get('checked', ''), 'topic': 'check', 'receipt': ''}
        if name in receipts:
            path, receipt = receipts[name]
            if receipt.get('finished', '') >= finding['finished']:
                finding.update(topic=receipt.get('topic', ''), finished=receipt.get('finished', ''))
            finding['receipt'] = str(path)
            failure = receipt.get('failures', {}).get(name)
            if failure:
                finding.update({'class': failure['class'], 'line': failure.get('line', '')})
            systemic = receipt.get('systemic')
            if systemic and name in systemic.get('contracts', ()):
                finding['systemic'] = systemic.get('cause', '')
            patch = project / '.contract-runs/repairs' / path.stem / 'candidate.patch'
            if receipt.get('repair', {}).get('state') == 'verified' and patch.is_file():
                finding['patch'] = str(patch)
        found[name] = finding
    return found
