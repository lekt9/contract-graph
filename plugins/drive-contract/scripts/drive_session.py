"""Project-local state and scheduling for one agent session."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
from tempfile import NamedTemporaryFile
from uuid import UUID
from regressions import witness_name

PLUGIN = Path(__file__).resolve().parents[1]
RUNTIME = PLUGIN / 'runtime'
sys.dont_write_bytecode = True
sys.path.insert(0, str(RUNTIME / 'historical/lib'))
import contract_core as core

SATISFIED = {'satisfied', 'merged'}


class Run:
    def __init__(self, project, session, *, codex=False):
        self.codex = codex
        self.project = Path(project).resolve(strict=True)
        self.session = str(UUID(session))
        self.directory = self.project / '.contract-runs'
        self.ledger = self.directory / f'{self.session}.jsonl'
        self.state_file = self.directory / f'{self.session}.drive.json'
        self.regression_file = self.directory / f'{self.session}.regressions.json'
        self.lock_file = self.directory / f'{self.session}.lock'
        for path in (self.directory, self.ledger, self.state_file, self.regression_file, self.lock_file):
            if path.is_symlink():
                raise ValueError(f'Contract run paths must be local files: {path}')
        os.environ['CONTRACTS_STORE'] = str(self.ledger)

    @contextmanager
    def lock(self):
        self.directory.mkdir(mode=0o700, exist_ok=True)
        with self.lock_file.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def load(self, path=None):
        path = path or self.state_file
        return json.loads(path.read_text()) if path.exists() else {}

    def save(self, state, destination=None):
        with NamedTemporaryFile(mode='w', dir=self.directory, delete=False) as temporary:
            temporary.write(json.dumps(state) + '\n')
            path = Path(temporary.name)
        path.replace(self.state_file if destination is None else destination)

    def command(self, *args):
        return shlex.join([
            'python3', str(PLUGIN / 'scripts/contract.py'),
            '--project', str(self.project), '--session', self.session,
            *(['--codex'] if self.codex else []), *args,
        ])


def node(cid):
    if not re.fullmatch(r'[0-9a-f]{8}', cid) or not (contract := core.get(cid)):
        raise ValueError(f'Unknown contract in this session: {cid}')
    return contract


def rows(ledger):
    if not ledger.exists():
        return []
    return [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]


def latest(events, kind):
    return {row['id']: row for row in events if row.get('event') == kind}


def wave_lines(events, sources):
    judgments = latest(events, 'judged')
    lines = []
    for source in dict.fromkeys(sources):
        wave = core.wavefront(source)
        targets = [(wave['parent'], 'parent'), (wave['root'], 'invocation root')]
        targets += [(cid, 'referrer') for cid in wave['referrers']]
        targets += [(cid, 'corroboration') for cid in wave['synapses']]
        targets += [(cid, 'blocker cleared') for cid, row in judgments.items()
                    if row.get('verdict') == 'HOLD' and source in row.get('blocked_by', [])]
        links = ', '.join(f'{relation} {cid}' for cid, relation in dict.fromkeys(targets) if cid)
        if links:
            lines.append(f'{source} fired → {links}')
    return lines


def next_step(root, events, registered):
    """Choose the first ready deepest child, then revisit its parents."""
    judged = latest(events, 'judged')
    checks = latest(events, 'iterated')
    tree = {}
    candidates = []
    settled = set()

    def visit(cid):
        if cid in tree:
            return
        contract = tree[cid] = node(cid)
        if contract['status'] in SATISFIED:
            settled.add(cid)
        for child in contract['children']:
            visit(child)
        candidates.append(cid)

    visit(root)
    removed = sorted({name for contract in tree.values()
                      if (name := witness_name(contract['action'])) and name not in registered})
    state = []
    ready = []
    for cid in candidates:
        contract = tree[cid]
        check = checks.get(cid, {})
        hold = judged.get(cid, {})
        blocked_by = [other for other in hold.get('blocked_by', [])
                      if node(other)['status'] not in SATISFIED]
        inhibited = core.active_inhibitors(cid)
        state.append((cid, contract['status'], contract['action'], blocked_by, inhibited,
                      check.get('action_exit'), check.get('action_result')))
        if cid in settled or contract['status'] == 'rejected' or blocked_by or inhibited:
            continue
        if any(child not in settled for child in contract['children']):
            continue
        # The archive recognizes a contract:<id> action as a reference.
        action = contract['action']
        if re.fullmatch(r'contract:[0-9a-f]{8}', action):
            if node(action.split(':', 1)[1])['status'] not in SATISFIED:
                continue
        ready.append(cid)

    fingerprint = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    return (ready[0] if ready else None), fingerprint, removed
