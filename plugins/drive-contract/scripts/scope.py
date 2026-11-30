"""Which standing contracts a session's own edits reach.

A session that armed no drive is held at Stop only for contracts it could have broken: one whose declared inputs,
definition or test file the session itself wrote. A contract with no inputs (a watch on CI, open pull requests or
another outside state) never holds such a session, since no edit made in it can move that state; the monitor and
repair runs own those.

What the session wrote is read from its transcript: the file-editing tools (Edit, Write, MultiEdit, NotebookEdit),
apply_patch file headers (Codex), and shell redirections and tee targets; or, for agy, from the files its adapter saw
the edit tools write. A file changed some other way by a shell command is not seen, so it holds nothing.

A contract on outside state is the monitor's, whatever the session wrote: one subscribed to `contract.tick` never holds
a session, and one with no inputs is not reached by writing its definition or its test. Declaring a watch on CI, or
editing the script that reads CI, cannot make CI green.
"""

import hashlib
import json
import os
from pathlib import PurePosixPath
import re

EDIT_TOOLS = {'Edit', 'Write', 'MultiEdit', 'NotebookEdit'}
SHELL_TOOLS = {'Bash', 'Shell'}
PATCH_FILE = re.compile(r'\*\*\* (?:Add|Update|Delete) File: ([^\\"\n]+)')
REDIRECT = re.compile(r'(?:>>?|\btee(?:\s+-a)?)[ \t]*([^\s;&|<>()`\'"]+)')


def _absolute(base, path):
    return os.path.realpath(os.path.join(base, os.path.expanduser(path.strip())))


def _tool_uses(entry):
    message = entry.get('message') if isinstance(entry, dict) else None
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, list):
        yield from (block for block in content if isinstance(block, dict) and block.get('type') == 'tool_use')


def written_paths(transcript, cwd):
    """Absolute paths the session's transcript shows it writing."""
    paths = set()
    try:
        with open(transcript, errors='replace') as lines:
            for line in lines:
                if 'File: ' in line:
                    paths.update(_absolute(cwd, raw) for raw in PATCH_FILE.findall(line))
                if '"tool_use"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                base = entry.get('cwd') or cwd if isinstance(entry, dict) else cwd
                for block in _tool_uses(entry):
                    arguments = block.get('input') if isinstance(block.get('input'), dict) else {}
                    if block.get('name') in EDIT_TOOLS:
                        target = arguments.get('file_path') or arguments.get('notebook_path')
                        if isinstance(target, str):
                            paths.add(_absolute(base, target))
                    elif block.get('name') in SHELL_TOOLS and isinstance(arguments.get('command'), str):
                        paths.update(_absolute(base, target) for target in REDIRECT.findall(arguments['command']))
    except (OSError, TypeError):
        return set()
    return paths


def glob_pattern(pattern):
    """The regular expression for a project-relative glob as Path.glob reads it (`**/` spans directories)."""
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith('**/', index):
            out.append('(?:.*/)?')
            index += 3
        elif pattern.startswith('**', index):
            out.append('.*')
            index += 2
        elif pattern[index] == '*':
            out.append('[^/]*')
            index += 1
        elif pattern[index] == '?':
            out.append('[^/]')
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile(''.join(out) + r'\Z')


def _relative(project, paths):
    root = os.path.realpath(project)
    return {PurePosixPath(os.path.relpath(path, root)).as_posix() for path in paths
            if path == root or path.startswith(root + os.sep)}


TICK = 'contract.tick'


def on_outside_state(contract):
    """A contract that watches outside state (CI, pull requests, a release) rather than files a session edits."""
    return TICK in contract.on or not contract.inputs


def session_writes(project, transcript, cwd, touched=()):
    """Project-relative paths the session wrote: from its transcript, plus `touched`, the paths a harness tracked
    itself (the agy adapter records each edit tool's file) for hosts whose transcript this module can't read."""
    written = written_paths(transcript, cwd) if transcript else set()
    written |= {_absolute(cwd, path) for path in touched or () if isinstance(path, str) and path.strip()}
    return _relative(project, written)


def writes_digest(project, written):
    """A fingerprint of the files the session wrote as they stand now: it changes when the session writes again."""
    root = os.path.realpath(project)
    parts = []
    for path in sorted(written):
        try:
            stat = os.stat(os.path.join(root, path))
            parts.append(f'{path}:{stat.st_mtime_ns}:{stat.st_size}')
        except OSError:
            parts.append(f'{path}:gone')
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()


def reached(project, contracts, transcript, cwd, touched=(), written=None):
    """Names of the contracts the session's writes reach, with every contract that requires one of them; never a
    contract on outside state."""
    if written is None:
        written = session_writes(project, transcript, cwd, touched)
    if not written:
        return set()
    names = set()
    for contract in contracts:
        if on_outside_state(contract):
            continue
        own = {f'.contracts/rules/{contract.rule}.json' if getattr(contract, 'rule', '')
               else f'.contracts/regressions/{contract.name}.json'}
        own.update(PurePosixPath(os.path.normpath(word)).as_posix() for word in contract.test
                   if isinstance(word, str) and not word.startswith('-') and '/' in word)
        patterns = [glob_pattern(pattern) for pattern in contract.inputs]
        if written & own or any(pattern.match(path) for pattern in patterns for path in written):
            names.add(contract.name)
    grew = True
    while grew:
        grew = False
        for contract in contracts:
            if (contract.name not in names and TICK not in contract.on
                    and names.intersection(contract.prerequisites)):
                names.add(contract.name)
                grew = True
    return names
