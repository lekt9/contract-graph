import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.request import urlopen


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class AffectedContracts(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.project = Path(workspace.name)
        self.registry = self.project / '.contracts/regressions'
        self.registry.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q'], cwd=self.project, check=True)
        self.write('witness.py', '''
import sys
from pathlib import Path
name, source = sys.argv[1:3]
print(f"executed {name}", flush=True)
raise SystemExit(Path(source).read_text() == "broken")
''')

    def write(self, file, value):
        (self.project / file).write_text(value)

    def define(self, name, source, **fields):
        self.write(source, 'good')
        definition = {
            'claim': name, 'test': [sys.executable, 'witness.py', name, source],
            'inputs': ['witness.py', source], 'cache': True, **fields,
        }
        (self.registry / f'{name}.json').write_text(json.dumps(definition))

    def check(self, *args, expected=0, env=None):
        result = subprocess.run(
            [sys.executable, str(CLI), 'check', *args], cwd=self.project,
            capture_output=True, text=True, timeout=15, env=env,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def executed(self, output):
        return [line.split()[1] for line in output.splitlines() if line.startswith('executed ')]

    def test_affected_check_runs_evidence_dependents_and_reuses_independent_passes(self):
        self.define('unit', 'source')
        self.define('integration', 'integration-case', uses_evidence_from=['unit'])
        self.define('acceptance', 'acceptance-case', uses_evidence_from=['integration'])
        self.define('ordering', 'ordering-case', requires=['unit'])
        self.define('unrelated', 'unrelated-case')
        self.define('live', 'live-case', cache=False)
        self.assertCountEqual(self.executed(self.check()),
                              ['unit', 'integration', 'acceptance', 'ordering', 'unrelated', 'live'])
        self.assertEqual(self.executed(self.check('--affected')), ['live'])

        self.write('source', 'updated')
        history = self.project / '.contract-runs/check-results.json'
        before_plan = history.read_bytes()
        plan = self.check('--affected', '--plan')
        self.assertIn('RUN unit: inputs changed (source)', plan)
        self.assertIn('RUN integration: upstream evidence changed or will refresh (unit)', plan)
        self.assertIn('RUN acceptance: upstream evidence changed or will refresh (integration)', plan)
        self.assertIn('REUSE unrelated: passing evidence matches', plan)
        self.assertIn('REUSE ordering: passing evidence matches', plan)
        self.assertEqual(self.executed(plan), [])
        self.assertEqual(history.read_bytes(), before_plan)

        server = subprocess.Popen([sys.executable, str(CLI), 'view'], cwd=self.project,
                                  stdout=subprocess.PIPE, text=True)
        try:
            url = server.stdout.readline().strip()
            self.assertTrue(url.startswith('http://127.0.0.1:'))

            def statuses():
                with urlopen(url + 'graph?session=standing', timeout=5) as response:
                    graph = json.load(response)
                return {node['name']: node['status'] for node in graph['nodes']}

            before = statuses()
            self.assertEqual(before['unit'], 'stale')
            self.assertEqual(before['acceptance'], 'stale')
            self.assertEqual(before['unrelated'], 'reused')
            rerun = self.check('--affected')
            self.assertEqual(self.executed(rerun), ['unit', 'integration', 'acceptance', 'live'])
            self.assertEqual(statuses()['unit'], 'pass')
            self.assertEqual(statuses()['ordering'], 'reused')
        finally:
            server.terminate()
            server.wait(timeout=5)
            server.stdout.close()

    def test_unowned_changes_run_the_full_graph_and_failed_gates_block_reuse(self):
        self.define('unit', 'source')
        self.define('ordering', 'ordering-case', requires=['unit'])
        self.define('unrelated', 'unrelated-case')
        self.check()

        self.write('unknown-file', 'new')
        fallback = self.check('--affected')
        self.assertIn('changed files have no declared owner (unknown-file)', fallback)
        self.assertCountEqual(self.executed(fallback), ['unit', 'ordering', 'unrelated'])
        self.assertEqual(self.executed(self.check('--affected')), [])

        self.write('source', 'broken')
        failure = self.check('--affected', expected=1)
        self.assertEqual(self.executed(failure), ['unit'])
        self.assertIn('FAIL unit', failure)
        self.assertIn('BLOCKED ordering', failure)
        self.assertIn('REUSED unrelated', failure)
        self.assertIn('RUN unit: last check failed', self.check('--affected', '--plan'))
        self.write('source', 'good')
        self.assertEqual(self.executed(self.check('--affected')), ['unit', 'ordering'])

    def test_checkout_drift_during_run_cannot_leave_a_reused_pass(self):
        self.define('unit', 'source')
        self.define('writer', 'writer-input', cache=False,
                    test=[sys.executable, '-c',
                          'from pathlib import Path; p = Path("source"); '
                          'p.write_text("broken") if Path("writer-input").read_text() == "mutate" else None'])
        self.check()
        self.write('writer-input', 'mutate')
        self.check('--affected', expected=1)
        history = json.loads((self.project / '.contract-runs/check-results.json').read_text())
        self.assertEqual(history['unit']['status'], 'STALE')
        self.assertNotIn('fingerprint', history['unit'])
        self.assertIn('FAIL unit', self.check('--affected', expected=1))

    def test_globs_track_ignored_inputs_and_environment_changes_invalidate_passes(self):
        self.write('.gitignore', 'fixtures/\n')
        (self.project / 'fixtures').mkdir()
        self.define('unit', 'fixtures/first', inputs=['witness.py', 'fixtures/*'])
        self.check()
        self.assertEqual(self.executed(self.check('--affected')), [])

        self.write('fixtures/second', 'new')
        self.assertIn('inputs changed (fixtures/second)', self.check('--affected', '--plan'))
        self.assertEqual(self.executed(self.check('--affected')), ['unit'])
        (self.project / 'fixtures/second').unlink()
        self.assertEqual(self.executed(self.check('--affected')), ['unit'])

        env = dict(os.environ, DRIVE_CONTRACT_TEST_TOOLCHAIN='alternate')
        self.assertIn('test runner or environment changed', self.check('--affected', '--plan', env=env))
        self.assertEqual(self.executed(self.check('--affected', env=env)), ['unit'])
        self.assertEqual(self.executed(self.check('--affected', env=env)), [])
