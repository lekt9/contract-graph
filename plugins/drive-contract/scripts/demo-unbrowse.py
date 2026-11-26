#!/usr/bin/env python3
"""Exercise SDK repair and manifest review on a scratch copy of Unbrowse."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import mkdtemp


MANIFEST = 'unbrowse-node/agent-api.json'
GENERATOR = 'unbrowse-sdk/codegen/generate.py'
TYPESCRIPT = 'unbrowse-sdk/typescript/src/generated.ts'
GENERATOR_INPUTS = ('integrations/sync-skills.py', 'skills/unbrowse/SKILL.md')
SAMPLE = (MANIFEST, GENERATOR, TYPESCRIPT, *GENERATOR_INPUTS,
          'unbrowse-sdk/typescript/src/adapters/tools.ts',
          'unbrowse-sdk/python/src/unbrowse/_generated.py',
          'unbrowse-sdk/python/src/unbrowse/adapters/_tools.py',
          'unbrowse-node/window/src/wire.zig',
          'integrations/openclaw/openclaw.plugin.json',
          'integrations/hermes/plugin.yaml',
          'integrations/hermes/tools.py',
          'integrations/codex/plugins/unbrowse/skills/unbrowse/SKILL.md',
          'integrations/openclaw/skills/unbrowse/SKILL.md',
          'integrations/hermes/skills/unbrowse/SKILL.md')


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n')


def run(project, source, revision):
    def git(*argv):
        return subprocess.check_output(['git', '-C', str(project), *argv])

    def cli(*argv, expected=0):
        driver = Path(__file__).resolve().with_name('contract.py')
        result = subprocess.run([sys.executable, str(driver), '--project', str(project), *argv])
        if result.returncode != expected:
            raise SystemExit(f'Expected exit {expected}, got {result.returncode}: {argv}')

    def event(delivery, expected):
        cli('event', 'sdk.changed', '--id', delivery, '--repair', expected=expected)
        key = hashlib.sha256(f'sdk.changed\0{delivery}'.encode()).hexdigest()
        path = project / '.contract-runs' / 'events' / f'{key}.json'
        return path, json.loads(path.read_text())

    revision = subprocess.check_output(
        ['git', '-C', str(source), 'rev-parse', '--verify', f'{revision}^{{commit}}'],
        text=True,
    ).strip()
    archive = subprocess.check_output(['git', '-C', str(source), 'archive', revision, '--', *SAMPLE])
    subprocess.run(['tar', '-xf', '-'], cwd=project, input=archive, check=True)
    print(f'Unbrowse revision {revision}\nScratch project {project}', flush=True)
    manifest = project / MANIFEST
    frozen = hashlib.sha256(manifest.read_bytes()).hexdigest()
    definitions = project / '.contracts' / 'regressions'
    definitions.mkdir(parents=True)
    write_json(definitions / 'manifest-review.json', {
        'claim': 'The API manifest matches the approved snapshot for this demo',
        'test': [sys.executable, '-c', 'from pathlib import Path; import hashlib, sys; '
                 f'sys.exit(hashlib.sha256(Path({MANIFEST!r}).read_bytes()).hexdigest() != {frozen!r})'],
        'verifier_inputs': [], 'inputs': [MANIFEST], 'on': ['sdk.changed'], 'repair': 'review',
    })
    write_json(definitions / 'sdk-generated.json', {
        'claim': 'The generated bindings agree with the approved API manifest',
        'test': [sys.executable, GENERATOR, '--check'],
        'verifier_inputs': [GENERATOR, *GENERATOR_INPUTS],
        'inputs': list(SAMPLE), 'uses_evidence_from': ['manifest-review'],
        'on': ['sdk.changed'], 'repair': [sys.executable, GENERATOR],
    })
    git('init', '-q')
    git('add', '.')
    git('-c', 'user.name=Contract Graph demo', '-c', 'user.email=contract-graph@localhost',
        '-c', 'core.hooksPath=/dev/null', 'commit', '--no-gpg-sign', '-qm', 'Unbrowse SDK fixture')
    cli('graph')
    cli('check')
    generated = project / TYPESCRIPT
    original = generated.read_bytes()
    drift = original + b'\n// Contract Graph demo: stale generated output\n'
    generated.write_bytes(drift)
    repair_path, repaired = event('generated-drift', 0)
    repair = repaired['repair']
    if (repair['state'] != 'verified' or repair['method'] != 'command' or repair.get('model_calls', 0)
            or generated.read_bytes() != drift or repaired['recheck'].get('sdk-generated') != 'PASS'):
        raise SystemExit(f'Expected a verified, isolated generator repair with zero model calls: {repair_path}')
    git('apply', '--check', repair['patch'])
    git('apply', repair['patch'])
    if generated.read_bytes() != original:
        raise SystemExit(f'The patch did not restore the original generated binding: {repair_path}')
    cli('check')

    data = json.loads(manifest.read_bytes())
    data['primitives'].pop()
    write_json(manifest, data)
    review_path, review = event('manifest-change', 1)
    if (review['repair'] != {'state': 'review-required', 'contracts': ['manifest-review']}
            or review['results'] != {'manifest-review': 'FAIL', 'sdk-generated': 'BLOCKED'}):
        raise SystemExit(f'Expected the manifest change to stop for review: {review_path}')
    cli('event', 'sdk.changed', '--id', 'generated-drift', '--repair')
    git('restore', '--', MANIFEST)
    cli('check')

    summary = project / 'demo-result.json'
    write_json(summary, {'revision': revision, 'verified_repair': str(repair_path),
                         'review_required': str(review_path), 'model_calls': 0})
    print(f'Demo passed. Evidence {summary}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path.home() / 'work' / 'unbrowse-core')
    parser.add_argument('--revision', default='origin/staging')
    args = parser.parse_args()
    project = Path(mkdtemp(prefix='contract-unbrowse-sdk-')).resolve()
    run(project, args.source.resolve(), args.revision)


if __name__ == '__main__':
    main()
