"""Plan affected checks from workspace contents and recorded passing evidence."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from typing import Optional

from regressions import Contract, WORKSPACE_HISTORY_KEY, definition_digest, definition_path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_digest(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return 'missing'
    if stat.S_ISLNK(mode):
        return 'link:' + digest(os.readlink(path))
    if not stat.S_ISREG(mode):
        raise ValueError(f'{path} is not a regular file')
    content = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(65536), b''):
            content.update(chunk)
    return f'{stat.S_IMODE(mode)}:{content.hexdigest()}'


def included(path):
    return path.parts and path.parts[0] not in {'.git', '.contract-runs'}


def checkout_files(project):
    def git(*args):
        result = subprocess.run(['git', *args], cwd=project, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=False)
        if result.returncode:
            raise ValueError('could not inspect the Git checkout')
        return result.stdout

    if Path(os.fsdecode(git('rev-parse', '--show-toplevel').rstrip(b'\n'))).resolve() != project:
        raise ValueError('affected checks require the root of a Git checkout')
    paths = (Path(os.fsdecode(raw)) for raw in
             git('ls-files', '-z', '--cached', '--others', '--exclude-standard').split(b'\0') if raw)
    files = {}
    parents = set()
    for path in sorted(set(paths)):
        if not included(path):
            continue
        parent = project / path.parent
        if parent not in parents:
            if parent.resolve() != parent:
                raise ValueError(f'checkout contains a symlink directory ({path.parent})')
            parents.add(parent)
        content = file_digest(project / path)
        if content != 'missing':
            files[path.as_posix()] = content
    return files


def input_files(project, contract, checkout):
    files = {}
    missing = []
    for pattern in contract.inputs:
        expanded = [path for path in project.glob(pattern)
                    if included(path.relative_to(project)) and (path.is_file() or path.is_symlink())]
        if not expanded:
            missing.append(pattern)
        for path in sorted(expanded):
            if path.resolve() != path:
                raise ValueError(f'symlink input {path.relative_to(project)}')
            name = path.relative_to(project).as_posix()
            files[name] = checkout[name] if name in checkout else file_digest(path)
    return files, missing


def executable_digest(project, command):
    if '/' in command:
        executable = project / command
    else:
        path = os.pathsep.join(str(project / part) for part in os.get_exec_path())
        found = shutil.which(command, path=path)
        if not found:
            raise ValueError(f'test executable unavailable: {command}')
        executable = Path(found)
    executable = executable.resolve(strict=True)
    return [str(executable), file_digest(executable)]


def changes(before, after):
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def describe(paths):
    return ', '.join(paths[:3]) + (f' and {len(paths) - 3} more' if len(paths) > 3 else '')


@dataclass
class Entry:
    contract: Contract
    evidence: dict
    reason: str
    reuse: bool = False
    observation: Optional[dict] = None


@dataclass
class Plan:
    entries: tuple
    checkout: Optional[dict] = None
    note: str = ''

    def evidence(self):
        return {entry.contract.name: entry.evidence for entry in self.entries}


def make_plan(project, contracts, history, *, affected, compare_runner=True):
    if not any(contract.cache for contract in contracts):
        reason = 'fresh check (cache disabled)' if affected else 'full check requested'
        return Plan(tuple(Entry(contract, {}, reason) for contract in contracts))

    try:
        checkout = checkout_files(project)
    except (OSError, ValueError) as error:
        return Plan(tuple(Entry(contract, {}, 'workspace inputs unavailable') for contract in contracts),
                    note=f'Running full selection because {error}')

    inputs = {}
    unavailable = {}
    for contract in contracts:
        try:
            inputs[contract.name], missing = input_files(project, contract, checkout)
            if missing:
                unavailable[contract.name] = f'no files match {describe(missing)}'
        except (OSError, RuntimeError, ValueError) as error:
            unavailable[contract.name] = f'cannot fingerprint inputs ({error})'

    previous = history.get(WORKSPACE_HISTORY_KEY, {})
    baseline = previous.get('files')
    fallback = ''
    if affected:
        if baseline is None:
            fallback = 'no prior full-workspace snapshot'
        else:
            attributed = {name for files in inputs.values() for name in files}
            attributed.update(definition_path(project, contract.name).relative_to(project).as_posix()
                              for contract in contracts)
            known_deletions = set(previous.get('covered', ())) - checkout.keys()
            unknown = [path for path in changes(baseline, checkout)
                       if path not in attributed and path not in known_deletions]
            if unknown:
                fallback = f'changed files have no declared owner ({describe(unknown)})'

    environment = digest([sys.version, sys.platform, sorted(os.environ.items())]) if compare_runner else None
    binaries = {}
    entries = {}
    consumed = {name for contract in contracts for name in contract.uses_evidence_from}
    for contract in contracts:
        name = contract.name
        evidence = {}
        prior = history.get(name, {})
        observation = prior.get('observation')
        upstream = {dep: entries[dep].evidence.get('fingerprint') for dep in contract.uses_evidence_from}

        if not contract.cache:
            reason = 'fresh check (cache disabled)'
        elif name in unavailable:
            reason = unavailable[name]
        elif any(key is None for key in upstream.values()):
            reason = 'upstream evidence requires a fresh check'
        else:
            try:
                if compare_runner:
                    executable = contract.test[0]
                    if executable not in binaries:
                        binaries[executable] = executable_digest(project, executable)
                    runner = digest([2, environment, binaries[executable]])
                else:
                    runner = prior.get('runner')
            except (OSError, RuntimeError, ValueError) as error:
                reason = f'cannot fingerprint test runner ({error})'
            else:
                definition = definition_digest(contract)
                files = inputs[name]
                evidence = {
                    'fingerprint': digest([definition, files, runner, upstream]),
                    'inputs': files, 'runner': runner,
                }
                if prior.get('status') == 'FAIL':
                    reason = 'last check failed'
                elif prior.get('status') == 'BLOCKED':
                    reason = 'last check was blocked'
                elif not prior.get('fingerprint'):
                    reason = 'no reusable passing result'
                elif name in consumed and (not isinstance(observation, dict)
                                           or not isinstance(observation.get('output'), str)
                                           or observation.get('status') != 'PASS'
                                           or observation.get('exit') != 0):
                    reason = 'upstream output is missing'
                elif prior.get('definition') != definition:
                    reason = 'contract definition changed'
                elif changed := changes(prior.get('inputs', {}), files):
                    reason = f'inputs changed ({describe(changed)})'
                elif prior.get('runner') != runner:
                    reason = 'test runner or environment changed'
                else:
                    refreshing = [dep for dep in upstream if not entries[dep].reuse]
                    if refreshing or prior['fingerprint'] != evidence['fingerprint']:
                        reason = 'upstream evidence changed or will refresh'
                        if refreshing:
                            reason += f' ({", ".join(refreshing)})'
                    else:
                        reason = ''

        reuse = affected and not fallback and not reason
        if reuse:
            reason = 'passing evidence matches'
        elif fallback:
            reason = fallback
        elif not affected:
            reason = 'full check requested'
        entries[name] = Entry(contract, evidence, reason, reuse, observation if reuse else None)

    snapshot = {
        'files': checkout,
        'covered': sorted({name for files in inputs.values() for name in files} |
                          {definition_path(project, contract.name).relative_to(project).as_posix()
                           for contract in contracts}),
    }
    return Plan(tuple(entries.values()), snapshot,
                f'Running full selection because {fallback}' if fallback else '')


def print_plan(plan, history):
    if plan.note:
        print(plan.note)
    if not plan.entries:
        print('No contract regressions')
    for entry in plan.entries:
        contract = entry.contract
        status = 'REUSE' if entry.reuse else 'RUN'
        waiting = [name for name in contract.prerequisites if history.get(name, {}).get('status') != 'PASS']
        condition = f' [waits for {", ".join(waiting)}]' if waiting else ''
        print(f'{status} {contract.name}: {entry.reason}{condition}')
