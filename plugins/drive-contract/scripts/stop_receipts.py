"""Identify the inputs covered by a completed Codex Stop request."""

from functools import lru_cache
import os
from pathlib import Path
import sys

from check_plan import digest, executable_digest, file_digest, included
from regressions import order, source_path


def environment():
    inputs = {key: value for key, value in os.environ.items()
              if key not in {'CODEX_TOOL_CALL_ID', 'CODEX_TURN_ID'}}
    return digest([sys.version, sys.platform, inputs])


def fingerprints(run, contracts, names):
    project = run.project
    runner = [str(project), run.session]
    result = {}

    @lru_cache(None)
    def content(path):
        if path.resolve() != path:
            raise ValueError('unresolved input')
        return file_digest(path)

    @lru_cache(None)
    def matches(pattern):
        if pattern in ('**', '**/*'):
            raise ValueError('unbounded workspace glob')
        if pattern.endswith('/**'):
            pattern += '/*'
        files = []
        for path in project.glob(pattern):
            if not included(path.relative_to(project)):
                continue
            if path.is_symlink():
                raise ValueError('symlink input')
            if not path.is_dir():
                files.append((str(path), content(path)))
        return sorted(files)

    @lru_cache(None)
    def executable(command):
        return executable_digest(project, command)

    for contract in order(contracts, sorted(names)):
        dependencies = [result[name] for name in contract.prerequisites]
        if None in dependencies:
            result[contract.name] = None
            continue
        try:
            files = [matches(pattern) for pattern in contract.inputs + (contract.verifier_inputs or ())]
            scripts = [content(project / arg) for arg in contract.test[1:]
                       if not arg.startswith('-') and not Path(arg).is_absolute()
                       and '..' not in Path(arg).parts and (project / arg).is_file()]
            result[contract.name] = digest([
                runner, contract.definition(), content(source_path(project, contract)),
                files, scripts, executable(contract.test[0]), dependencies,
            ])
        except (OSError, RuntimeError, ValueError):
            result[contract.name] = None
    return result


def begin_check(run, contracts, selected):
    """A started check supersedes earlier results even if it is interrupted."""
    with run.lock():
        state = run.load(run.regression_file)
        if not state.get('requested') and not state.get('settled'):
            return {}
        dirty = set()
        names = {item.name for item in selected}
        requested = names.intersection(set(state.get('requested', ())) | state.get('settled', {}).keys())
        for item in order(contracts):
            if item.name in names or dirty.intersection(item.prerequisites):
                dirty.add(item.name)
                for field in ('settled', 'results', 'checked'):
                    state.get(field, {}).pop(item.name, None)
        run.save(state, run.regression_file)
    return fingerprints(run, contracts, requested) if requested else {}


def pending(state, names, current):
    results = state.get('results', {})
    checked = state.pop('checked', {})
    runner = environment()
    if runner != state.get('runner'):
        state.pop('settled', None)
        checked.clear()
    state['runner'] = runner
    settled = state.setdefault('settled', {})
    for name in names:
        fingerprint = current[name]
        if not fingerprint or fingerprint != settled.get(name) or results.get(name, 'PASS') != 'PASS':
            settled.pop(name, None)
        if results.get(name) == 'PASS':
            if fingerprint and fingerprint == checked.get(name):
                settled[name] = fingerprint
            elif fingerprint:
                results.pop(name)
    remaining = names - settled.keys()
    state['requested'] = sorted(remaining)
    return remaining
