"""Attribute Codex edits to the checkout that received them."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import UUID

from scope import written_paths


HEADER = re.compile(r'\*\*\* (?:Add File|Update File|Delete File|Move to): ([^\r\n\\]+)')


def _edits(transcript, cwd):
    base = cwd
    codex = legacy = False
    complete = False
    edits = []
    try:
        with open(transcript, errors='replace') as lines:
            for line in lines:
                if not any(key in line for key in ('turn_context', 'task_started', 'task_complete',
                                                  'File: ', 'Move to:', '"tool_use"')):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if not isinstance(row.get('payload'), dict):
                    legacy |= 'message' in row and '"tool_use"' in line
                    continue
                codex = True
                payload = row['payload']
                if row.get('type') == 'event_msg':
                    if payload.get('type') == 'task_complete':
                        complete = True
                    elif payload.get('type') == 'task_started' and complete:
                        edits.clear()
                        complete = False
                        base = cwd
                    continue
                if row.get('type') == 'turn_context' and isinstance(payload.get('cwd'), str) and '\0' not in payload['cwd']:
                    base = Path(payload['cwd'])
                if row.get('type') != 'response_item' or payload.get('type') != 'custom_tool_call':
                    continue
                name, data = payload.get('name'), payload.get('input')
                if name in ('apply_patch', 'exec') and isinstance(data, str):
                    for target in HEADER.findall(data):
                        if target.strip() and '\0' not in target:
                            edits.append((base, target.strip(), name == 'exec'))
        yield from edits
        if legacy and not codex:
            for path in written_paths(transcript, cwd):
                yield cwd, path, False
    except (TypeError, OSError):
        return


def _git(tree, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    try:
        data = subprocess.check_output(
            ['git', '--no-optional-locks', '--literal-pathspecs', '-c', 'core.fsmonitor=false',
             '-c', 'core.hooksPath=/dev/null', *args], cwd=tree, stderr=subprocess.DEVNULL, timeout=1,
            env=dict(env, GIT_NO_LAZY_FETCH='1', GIT_TERMINAL_PROMPT='0'))
        return os.fsdecode(data).split('\0')
    except (OSError, subprocess.SubprocessError):
        return []


def _changed(tree, paths):
    rows = _git(tree, 'status', '--porcelain', '-z', '-uall', '--no-renames',
                '--ignore-submodules=all', '--', *sorted(paths))
    return {row[3:] for row in rows if row} if rows else None


def _owned_tasks(trees, project, session):
    owner = hashlib.sha256(session.encode()).hexdigest()[:20]
    tasks = Path.home() / '.local/state/work-checkpoints/tasks'
    for record in tasks.glob('*.json'):
        try:
            task = json.loads(record.read_text())
            if (not isinstance(task, dict) or task.get('owner') != owner or task.get('retired')
                    or task.get('verified') or not isinstance(task.get('path'), str)):
                continue
            tree = Path(task['path'])
            if tree == project or not tree.is_absolute() or tree.name != record.stem:
                continue
            if tree not in trees:
                if task.get('id') != tree.name or not isinstance(task.get('repo'), str):
                    continue
                link = (tree / '.git').read_text().strip()
                registration = Path(link.removeprefix('gitdir: '))
                if (not link.startswith('gitdir: ') or not registration.is_absolute()
                        or registration.parent != Path(task['repo']) / 'worktrees'
                        or (registration / 'locked').read_text().strip() != 'work-task ' + tree.name
                        or (registration / 'gitdir').read_text().strip() != str(tree / '.git')):
                    continue
            yield tree, task
        except (OSError, ValueError):
            continue


def _wrapped_paths(tasks, paths):
    for tree, task in tasks.items():
        changed = _changed(tree, paths) or set()
        refs = [task.get('base'), task.get('commit')]
        if all(isinstance(ref, str) and re.fullmatch('[0-9a-f]{40}', ref) for ref in refs):
            changed.update(_git(tree, 'diff-tree', '--no-ext-diff', '--name-only', '-r', '-z',
                                *refs, '--', *sorted(paths)))
        for path in paths.intersection(changed):
            yield tree, path


def projects(project, event, *, relocated=None):
    project = project.resolve()
    result = {project: set()}
    cwd = Path(event['cwd'])
    direct = {cwd / path for path in event.get('touched_files') or () if isinstance(path, str) and path}
    wrapped = set()
    for base, path, helper in _edits(event.get('transcript_path'), cwd):
        path = Path(path)
        if helper and base == project and not path.is_absolute() and '..' not in path.parts:
            wrapped.add(path.as_posix())
        else:
            direct.add(base / path)
    trees = {project}
    if (project / '.git').exists():
        trees.update(Path(row[9:]) for row in _git(project, 'worktree', 'list', '--porcelain', '-z')
                     if row.startswith('worktree ') and Path(row[9:]).is_dir())
    session = str(UUID(event['session_id']))
    tasks = dict(_owned_tasks(trees, project, session))
    trees.update(tasks)
    for tree in trees:
        directory = tree / '.contract-runs'
        if any((directory / f'{session}.{kind}.json').is_file() for kind in ('regressions', 'drive')):
            result.setdefault(tree, set())
    if wrapped and tasks:
        moved = set()
        for tree, path in _wrapped_paths(tasks, wrapped):
            moved.add(path)
            direct.add(tree / path)
        if moved:
            local = _changed(project, moved)
            if local is None and not (project / '.git').exists():
                local = {path for path in moved if (project / path).exists()}
            if local is not None:
                wrapped -= moved - local
                if relocated is not None:
                    relocated.update(path for path in moved - local if not (project / path).exists())
    direct.update(project / path for path in wrapped)
    roots = sorted(trees, key=lambda tree: len(tree.parts), reverse=True)
    for target in direct:
        try:
            path = target.resolve()
        except (OSError, ValueError, RuntimeError):
            continue
        for tree in roots:
            if tree in path.parents:
                result.setdefault(tree, set()).add(path.relative_to(tree).as_posix())
                break
    return result
