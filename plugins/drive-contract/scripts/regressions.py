"""Compile repository contract definitions and run their tests in dependency order."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import shlex
import subprocess
import sys
from tempfile import NamedTemporaryFile


WITNESS_PREFIX = 'DRIVE_CONTRACT_REGRESSION='
NAME_PATTERN = re.compile(r'[a-z0-9][a-z0-9_-]*')
EVENT_PATTERN = re.compile(r'[a-z][a-z0-9._-]{0,95}')
WORKSPACE_HISTORY_KEY = '_workspace'


@dataclass(frozen=True)
class Contract:
    name: str
    claim: str
    test: tuple
    requires: tuple
    uses_evidence_from: tuple = ()
    inputs: tuple = ()
    cache: bool = False
    on: tuple = ()
    scope: str = ''
    sources: tuple = ()
    supersedes: tuple = ()
    match_phrases: tuple = ()
    repair_paths: tuple = ()

    @property
    def prerequisites(self):
        return tuple(dict.fromkeys(self.requires + self.uses_evidence_from))

    def definition(self):
        data = {'claim': self.claim, 'test': self.test}
        for key in ('requires', 'uses_evidence_from', 'inputs', 'cache', 'on', 'scope', 'sources', 'supersedes', 'match_phrases', 'repair_paths'):
            if value := getattr(self, key):
                data[key] = value
        return data


def registry(project):
    contracts = project / '.contracts'
    directory = contracts / 'regressions'
    for path in (contracts, directory):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f'Expected a local contract definitions directory: {path}')
    return directory


def definitions(project):
    return sorted(registry(project).glob('*.json'))


def definition_path(project, name):
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError(f'Invalid contract name: {name}')
    return registry(project) / f'{name}.json'


def read_contract(project, path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Expected a local contract file: {path.relative_to(project)}')
    definition_path(project, path.stem)
    return parse_contract(path.stem, json.loads(path.read_text()))


def parse_contract(name, data):
    fields = {'claim', 'test', 'requires', 'uses_evidence_from', 'inputs', 'cache', 'on',
              'scope', 'sources', 'supersedes', 'match_phrases', 'repair_paths'}
    if not isinstance(data, dict) or set(data) - fields:
        raise ValueError(f'{name} contains an invalid contract definition')
    claim = data.get('claim')
    test = data.get('test')
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError(f'{name} must name the behavior in claim')
    if (not isinstance(test, list) or not test or not test[0]
            or not all(isinstance(arg, str) and '\0' not in arg for arg in test)):
        raise ValueError(f'{name} must supply a test command as a nonempty argv array')
    values = {}
    for key in ('requires', 'uses_evidence_from', 'inputs', 'on', 'sources', 'supersedes', 'match_phrases', 'repair_paths'):
        items = data.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ValueError(f'{name} {key} must be an array of strings')
        values[key] = tuple(dict.fromkeys(items))
    for key in ('inputs', 'repair_paths'):
        reserved = {'.git', '.contract-runs'} | ({'.contracts'} if key == 'repair_paths' else set())
        for pattern in values[key]:
            path = PurePosixPath(pattern)
            if (not path.parts or path.is_absolute() or '..' in path.parts or '\0' in pattern
                    or path.parts[0] in reserved):
                raise ValueError(f'{name} {key} must be project-relative files or globs: {pattern}')
    cache = data.get('cache', False)
    if not isinstance(cache, bool) or (cache and not values['inputs']):
        raise ValueError(f'{name} cache must be a boolean and true requires declared inputs')
    if any(not EVENT_PATTERN.fullmatch(event) for event in values['on']):
        raise ValueError(f'{name} on must contain event names such as schema.updated')
    scope = data.get('scope', '')
    if not isinstance(scope, str) or scope != scope.strip():
        raise ValueError(f'{name} scope must be a trimmed string')
    if any(not phrase.strip() for phrase in values['match_phrases']):
        raise ValueError(f'{name} match_phrases must contain nonempty phrases')
    if any(not source.strip() for source in values['sources']):
        raise ValueError(f'{name} sources must contain nonempty references')
    if any(not NAME_PATTERN.fullmatch(target) for target in values['supersedes']):
        raise ValueError(f'{name} supersedes must contain contract names')
    return Contract(name, claim, tuple(test), cache=cache, scope=scope, **values)


def order(contracts, targets=()):
    """Validate the graph and return prerequisites before their dependents."""
    ordered = {}
    visiting = []

    def visit(name):
        if name in ordered:
            return
        if name in visiting:
            cycle = visiting[visiting.index(name):] + [name]
            raise ValueError(f'Contract dependency cycle: {" -> ".join(cycle)}')
        if name not in contracts:
            source = f' required by {visiting[-1]}' if visiting else ''
            raise ValueError(f'Unknown contract {name}{source}')
        contract = contracts[name]
        visiting.append(name)
        for dependency in contract.prerequisites:
            visit(dependency)
        visiting.pop()
        ordered[name] = contract

    for name in targets or contracts:
        visit(name)
    return tuple(ordered.values())


def load_registry(project):
    return {path.stem: read_contract(project, path) for path in definitions(project)}


def replacements(contracts):
    replaced_by = {}
    for contract in contracts.values():
        for target in contract.supersedes:
            if target not in contracts:
                raise ValueError(f'{contract.name} supersedes unknown contract {target}')
            if contracts[target].scope != contract.scope:
                raise ValueError(f'{contract.name} and {target} must have the same scope to supersede')
            if target in replaced_by:
                raise ValueError(f'{target} has multiple replacements: {replaced_by[target]}, {contract.name}')
            replaced_by[target] = contract.name

    for name in replaced_by:
        visited = set()
        while name in replaced_by:
            if name in visited:
                raise ValueError(f'Contract supersession cycle at {name}')
            visited.add(name)
            name = replaced_by[name]
    return replaced_by


def active_contracts(contracts, replaced_by):
    active = {name: contract for name, contract in contracts.items() if name not in replaced_by}
    for contract in active.values():
        for dependency in contract.prerequisites:
            if dependency in replaced_by:
                raise ValueError(f'{contract.name} requires superseded contract {dependency}. Update the dependency.')
    return active


def load(project):
    contracts = load_registry(project)
    return active_contracts(contracts, replacements(contracts))


def archive_action(name, argv):
    return WITNESS_PREFIX + name + ' ' + shlex.join(argv)


def witness_name(action):
    if action.startswith(WITNESS_PREFIX):
        return action[len(WITNESS_PREFIX):].split(' ', 1)[0]
    return None


@contextmanager
def mutation_lock(project):
    directory = project / '.contract-runs'
    lock_file = directory / 'regression-registry.lock'
    if directory.is_symlink() or lock_file.is_symlink():
        raise ValueError(f'Contract lock must be local to the project: {lock_file}')
    directory.mkdir(mode=0o700, exist_ok=True)
    with lock_file.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def register(project, contract):
    path = definition_path(project, contract.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as temporary:
        temporary.write(json.dumps(contract.definition(), indent=2) + '\n')
        scratch = path.parent / os.path.basename(temporary.name)
    try:
        os.link(scratch, path)
    finally:
        scratch.unlink()
    print(f'Regression definition: {path.relative_to(project)}')


def validate_declaration(project, name, data):
    contracts = load_registry(project)
    definition_path(project, name)
    if name in contracts:
        raise ValueError(f'Contract already exists: {name}')
    if not data['test']:
        raise ValueError('Supply a claim and a real unit or behavioral test command after --test')
    contract = contracts[name] = parse_contract(name, data)
    order(active_contracts(contracts, replacements(contracts)))
    return contract


def remove(project, name):
    contracts = load_registry(project)
    if name not in contracts:
        raise ValueError(f'Unknown contract {name}')
    replaced_by = replacements(contracts)
    if name in replaced_by or contracts[name].supersedes:
        raise ValueError(f'{name} is part of a supersession chain. Review the registry before editing it.')
    active = active_contracts(contracts, replaced_by)
    dependents = [contract.name for contract in active.values() if name in contract.prerequisites]
    if dependents:
        raise ValueError(f'{name} is required by {", ".join(dependents)}. Update those declarations first.')
    path = definition_path(project, name)
    path.unlink()
    try:
        history = read_check_history(project)
        if name in history:
            del history[name]
            write_check_history(project, history)
    except (OSError, ValueError) as error:
        print(f'Check history unavailable: {error}', file=sys.stderr)
    print(f'Removed {path.relative_to(project)}')


def definition_digest(contract):
    definition = [contract.claim, contract.test, contract.requires]
    if contract.uses_evidence_from or contract.inputs or contract.cache:
        definition.extend((contract.uses_evidence_from, contract.inputs, contract.cache))
    if contract.on:
        definition.append({'on': contract.on})
    if contract.scope or contract.supersedes:
        definition.append({'scope': contract.scope, 'supersedes': contract.supersedes})
    if contract.repair_paths:
        definition.append({'repair_paths': contract.repair_paths})
    return hashlib.sha256(json.dumps(definition).encode()).hexdigest()


def check_history(project):
    directory = project / '.contract-runs'
    path = directory / 'check-results.json'
    if directory.is_symlink() or path.is_symlink():
        raise ValueError(f'Contract check history must be local to the project: {path}')
    return path


def read_check_history(project):
    path = check_history(project)
    try:
        history = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(history, dict):
        raise ValueError(f'Expected an object in {path}')
    return history


def write_check_history(project, history):
    path = check_history(project)
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as temporary:
        temporary.write(json.dumps(history) + '\n')
        scratch = path.parent / os.path.basename(temporary.name)
    scratch.replace(path)


def save_check_results(project, contracts, results, started, evidence, reused, workspace, observations):
    if not results:
        return
    with mutation_lock(project):
        history = read_check_history(project)
        finished = datetime.now(timezone.utc).isoformat()
        current = {entry.stem for entry in definitions(project)}
        history = {name: value for name, value in history.items()
                   if name in current or name == WORKSPACE_HISTORY_KEY}
        for contract in contracts:
            name = contract.name
            if name in current and history.get(name, {}).get('started', '') <= started:
                previous = history.get(name, {})
                history[name] = {
                    'status': results[name], 'started': started, 'checked': finished,
                    'definition': definition_digest(contract),
                }
                if results[name] == 'PASS':
                    history[name].update(evidence.get(name, {}))
                    if name in observations:
                        history[name]['observation'] = observations[name]
                if name in reused and results[name] == 'PASS':
                    history[name].update(reused=True, checked=previous.get('checked', finished))
        if workspace is not None and history.get(WORKSPACE_HISTORY_KEY, {}).get('started', '') <= started:
            history[WORKSPACE_HISTORY_KEY] = {**workspace, 'started': started}
        write_check_history(project, history)


def check(project, plan, *, affected=False, whole_workspace=True):
    from check_plan import make_plan
    from contract_worker import check_environment, run_check

    started = datetime.now(timezone.utc).isoformat()
    results = {}
    reused = set()
    contracts = tuple(entry.contract for entry in plan.entries)
    consumed = {name for contract in contracts for name in contract.uses_evidence_from}
    observations = {}
    if affected and plan.note:
        print(plan.note, flush=True)
    for entry in plan.entries:
        contract = entry.contract
        name = contract.name
        label = f'{contract.claim} [{shlex.join(contract.test)}]'
        blocked = [dep for dep in contract.prerequisites if results[dep] != 'PASS']
        if blocked:
            status, detail = 'BLOCKED', f' (requires {", ".join(blocked)})'
        elif entry.reuse:
            status, detail = 'PASS', ''
            reused.add(name)
            if entry.observation is not None:
                observations[name] = entry.observation
        else:
            print(f'CHECK {name} {label}', flush=True)
            try:
                upstream = {dependency: observations[dependency] for dependency in contract.uses_evidence_from}
                if name in consumed:
                    observation = run_check(contract.test, project, upstream, timeout=None, echo=True)
                    observations[name] = observation
                    status = observation['status']
                    detail = '' if status == 'PASS' else f' ({observation.get("exit", observation["output"])})'
                else:
                    result = subprocess.run(
                        contract.test, cwd=project, env=check_environment(upstream),
                        stdin=subprocess.DEVNULL, check=False,
                    )
                    status = 'PASS' if result.returncode == 0 else 'FAIL'
                    detail = '' if status == 'PASS' else f' (exit {result.returncode})'
            except (OSError, ValueError) as error:
                status, detail = 'FAIL', f' ({error})'
        display = 'REUSED' if name in reused else status
        print(f'{display} {name} {label}{detail}', flush=True)
        results[name] = status
    if not results:
        print('No contract regressions')
    evidence = plan.evidence()
    workspace = plan.checkout
    if workspace is not None:
        try:
            current = load(project)
            names = {contract.name for contract in contracts}
            same_graph = (
                all(current.get(contract.name) == contract for contract in contracts)
                and (not whole_workspace or set(current) == names)
            )
            after = make_plan(project, contracts, {}, affected=False) if same_graph else None
        except (OSError, ValueError):
            after = None
        if after is None or after.checkout != workspace or after.evidence() != evidence:
            workspace, evidence = None, {}
            if affected:
                print('Inputs changed during the check. Run it again for current evidence.', file=sys.stderr)
                results = {name: 'STALE' if status == 'PASS' else status for name, status in results.items()}
    try:
        save_check_results(project, contracts, results, started, evidence, reused,
                           workspace if whole_workspace else None, observations)
    except (OSError, ValueError) as error:
        print(f'Could not record check history: {error}', file=sys.stderr)
    return results
