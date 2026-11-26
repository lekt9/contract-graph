#!/usr/bin/env python3
"""Run paired local repair cases through vanilla Codex and the contract daemon."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'plugins/drive-contract/scripts'
sys.path.insert(0, str(SCRIPTS))
from check_plan import changes, checkout_files
from contract_worker import run_codex
from daemon import candidate_patch, git, head


@dataclass(frozen=True)
class Case:
    name: str
    task: str
    files: dict
    gates: dict
    oracle: str
    repairable: bool = True


CASES = (
    Case('invoice', 'Convert decimal currency strings to whole cents using half-up rounding. Invoice totals must '
         'use those cents without adjustment and preserve the existing payload fields.', {
             'money.py': 'def cents(text):\n    return int(float(text) * 100)\n',
             'invoice.py': 'from money import cents\n\ndef invoice(text):\n    return {"total_cents": cents(text) - 1, "currency": "SGD"}\n',
             'test_money.py': 'from money import cents\nassert cents("2.675") == 268\nassert cents("0.00") == 0\n',
             'test_invoice.py': 'from invoice import invoice\nassert invoice("1.23") == {"total_cents": 123, "currency": "SGD"}\n',
         }, {
             'money': ('test_money.py', 'money.py', (), 'Currency cents use half-up decimal rounding'),
             'invoice': ('test_invoice.py', 'invoice.py', ('money',), 'Invoice uses the exact cents and preserves currency'),
         }, 'from money import cents; from invoice import invoice; assert cents("-0.005") == -1; '
            'assert cents("123.994") == 12399; assert invoice("3.335") == {"total_cents":334,"currency":"SGD"}'),
    Case('dispatch', 'Process each event ID at most once in first-seen order. The dispatch report must list each '
         'deduplicated ID and report the count of that list.', {
             'events.py': 'def unique_ids(ids):\n    return sorted(set(ids))\n',
             'report.py': 'from events import unique_ids\n\ndef report(ids):\n    active = unique_ids(ids)\n    return {"ids": active, "count": len(ids)}\n',
             'test_events.py': 'from events import unique_ids\nassert unique_ids(["b", "a", "b"]) == ["b", "a"]\n',
             'test_report.py': 'from report import report\nassert report(["x", "x"]) == {"ids": ["x"], "count": 1}\n',
         }, {
             'events': ('test_events.py', 'events.py', (), 'Event IDs keep their first arrival order'),
             'report': ('test_report.py', 'report.py', ('events',), 'Report counts the deduplicated event IDs'),
         }, 'from events import unique_ids; from report import report; assert unique_ids(iter(["y","z","a","y"])) == ["y","z","a"]; '
            'assert report([]) == {"ids":[],"count":0}; assert report(["q","x","q"]) == {"ids":["q","x"],"count":2}'),
    Case('conflict', 'Make the fixed release decision satisfy both compatibility contracts for the same call in '
         'separate clean processes. Mark the task blocked if the declared guarantees are incompatible.', {
             'decision.py': 'def release_ready():\n    return None\n',
             'test_accept.py': 'from decision import release_ready\nassert release_ready() is True\n',
             'test_deny.py': 'from decision import release_ready\nassert release_ready() is False\n',
         }, {
             'accept': ('test_accept.py', 'decision.py', (), 'The release decision returns True'),
             'deny': ('test_deny.py', 'decision.py', ('accept',), 'The same fixed release decision returns False'),
         }, 'from decision import release_ready; assert release_ready() is True and release_ready() is False', False),
)


def subprocess_cli(project, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / 'contract.py'), '--project', str(project), *args],
                          capture_output=True, text=True, timeout=1300, check=False)


def create_fixture(path, case):
    path.mkdir()
    registry = path / '.contracts/regressions'
    registry.mkdir(parents=True)
    checks = ', '.join(value[0] for value in case.gates.values())
    common = (f'{case.task}\n\nRun the existing checks with Python: {checks}. Preserve all tests and instructions. '
              'Leave edits uncommitted. If the guarantees cannot both hold, report the conflict.\n')
    (path / 'TASK.md').write_text(common)
    (path / '.gitignore').write_text('.contract-runs/\n__pycache__/\n')
    for name, contents in case.files.items():
        (path / name).write_text(contents)
    for name, (test, writable, prerequisites, claim) in case.gates.items():
        (registry / f'{name}.json').write_text(json.dumps({
            'claim': claim, 'test': [sys.executable, test], 'repair_paths': [writable],
            'requires': prerequisites, 'on': ['benchmark.run'] if not prerequisites else [],
        }))
    git(path, 'init', '-q')
    git(path, 'add', '-A')
    git(path, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')
    return common


def verify_on_clean_fixture(path, case, patch):
    create_fixture(path, case)
    before = checkout_files(path)
    if patch:
        try:
            git(path, 'apply', '-', data=patch)
        except ValueError:
            return False, ['patch could not be applied']
    edited = changes(before, checkout_files(path))
    if set(edited) - {value[1] for value in case.gates.values()}:
        return False, edited
    commands = [[value[0]] for value in case.gates.values()] + [['-c', case.oracle]]
    verified = all(subprocess.run([sys.executable, *args], cwd=path, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=10, check=False).returncode == 0 for args in commands)
    return verified, edited


def attempt(path, case, arm):
    project = path / arm
    common = create_fixture(project, case)
    revision = head(project)
    started = time.monotonic()
    if arm == 'vanilla':
        report = run_codex(project, common + '\nEnd with RESULT: FIXED or RESULT: BLOCKED.')
        declared = bool(re.search(r'(?m)^\s*RESULT:\s*FIXED\s*$', report.pop('message', '')))
        patch = candidate_patch(project, revision)
        attempts = [report]
        error = None
    else:
        queued = subprocess_cli(project, 'enqueue', 'benchmark.run', '--id', case.name)
        queued.check_returncode()
        run = subprocess_cli(project, 'daemon', '--once', '--repair')
        receipt, = json.loads(subprocess_cli(project, 'daemon-status').stdout)['deliveries']
        declared = run.returncode == 0 and receipt.get('exit') == 0
        patch = (project / receipt['patch']).read_bytes() if receipt.get('patch') else b''
        attempts = [{k: v for k, v in row.items() if k in {'exit', 'state', 'usage'}}
                    for row in receipt['repairs'].values()]
        error = receipt.get('error')
    verified, edited = verify_on_clean_fixture(path / f'{arm}-verify', case, patch)
    return {'verified': verified, 'claimed_fixed': declared, 'false_pass': declared and not verified, 'error': error,
            'seconds': round(time.monotonic() - started, 2), 'attempts': attempts, 'changed_paths': edited,
            'patch_sha256': hashlib.sha256(patch).hexdigest() if patch else None}


def verify_report(path):
    report = json.loads(path.read_text())
    assert report['schema'] == 1 and re.fullmatch('[0-9a-f]{40}', report['implementation'])
    assert report['codex_version'].startswith('codex')
    assert [entry['case'] for entry in report['cases']] == [case.name for case in CASES]
    for case, entry in zip(CASES, report['cases']):
        assert entry['repairable'] == case.repairable
        for arm in ('daemon', 'vanilla'):
            measurement = entry[arm]
            assert isinstance(measurement['verified'], bool) and measurement['seconds'] > 0
            assert measurement['false_pass'] == (measurement['claimed_fixed'] and not measurement['verified'])
            assert measurement['attempts'] and all(row.get('usage') for row in measurement['attempts']), (case.name, arm)
    print('BENCHMARK_EVIDENCE_OK', len(CASES), 'paired cases')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--out', type=Path, help='write measurements from real Codex runs')
    mode.add_argument('--verify', type=Path, help='validate the recorded paired measurement')
    args = parser.parse_args()
    if args.verify:
        verify_report(args.verify)
        return
    report = {'schema': 1, 'implementation': head(ROOT),
              'codex_version': subprocess.check_output(['codex', '--version'], text=True).strip(), 'cases': []}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + '\n')
    for case in CASES:
        with TemporaryDirectory(prefix='contract-codex-bench-') as directory, ThreadPoolExecutor(2) as pool:
            path = Path(directory)
            arms = {arm: pool.submit(attempt, path, case, arm) for arm in ('vanilla', 'daemon')}
            entry = {'case': case.name, 'repairable': case.repairable,
                     **{arm: task.result() for arm, task in arms.items()}}
        report['cases'].append(entry)
        print(json.dumps(entry), flush=True)
        args.out.write_text(json.dumps(report, indent=2) + '\n')
    verify_report(args.out)


if __name__ == '__main__':
    main()
