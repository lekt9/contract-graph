import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class ContractMonitor(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve()
        self.definitions = self.project / '.contracts' / 'regressions'
        self.definitions.mkdir(parents=True)
        self.prefix = [sys.executable, str(CLI), '--project', str(self.project)]
        self.env = dict(os.environ)
        self.env['PATH'] = str(self.project) + os.pathsep + os.environ.get('PATH', '')
        self.env['CODEX_THREAD_ID'] = 'inherited-thread-must-not-be-reused'

    def declare(self, name, **fields):
        test = fields.pop('test', [sys.executable, '-c', 'pass'])
        data = {'claim': f'{name} guarantee', 'test': test, **fields}
        (self.definitions / f'{name}.json').write_text(json.dumps(data))

    def run_cli(self, *args, expected=0):
        result = subprocess.run(
            [*self.prefix, *args], env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def receipts(self):
        return [json.loads(path.read_text()) for path in
                (self.project / '.contract-runs' / 'events').glob('*.json')]

    def test_event_fires_dependents_and_repair_wakes_once_until_recovery(self):
        self.declare('schema', on=['schema.updated'], verifier_inputs=[],
                     test=[sys.executable, '-c', 'from pathlib import Path; assert Path("schema.txt").read_text() == "ok"'])
        self.declare('client', uses_evidence_from=['schema'], requires=['support'], verifier_inputs=[])
        self.declare('support', verifier_inputs=[])
        self.declare('unrelated')
        source = self.project / 'schema.txt'
        source.write_text('broken')
        log = self.project / '.contract-runs' / 'agent-log'
        launcher = self.project / 'codex'
        launcher.write_text(
            f'#!{sys.executable}\n'
            'import json, os, sys\n'
            'from pathlib import Path\n'
            'assert "CODEX_THREAD_ID" not in os.environ\n'
            f'with Path({str(log)!r}).open("a") as log:\n'
            '    print(json.dumps({"argv": sys.argv[1:], "prompt": sys.stdin.read()}), file=log)\n'
            'if Path("repair-now").exists():\n'
            '    Path("schema.txt").write_text("ok")\n'
        )
        launcher.chmod(0o700)
        subprocess.run(['git', 'init', '-q'], cwd=self.project, check=True)
        subprocess.run(['git', 'add', '.'], cwd=self.project, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'fixture'], cwd=self.project, check=True)

        first = self.run_cli('event', 'schema.updated', '--id', 'delivery-1', '--repair', expected=1)
        self.assertIn('FAIL schema', first)
        self.assertIn('BLOCKED client', first)
        self.assertIn('PASS support', first)
        self.assertNotIn('unrelated guarantee', first)
        duplicate = self.run_cli('event', 'schema.updated', '--id', 'delivery-1', '--repair', expected=1)
        self.assertIn('Already processed', duplicate)
        self.run_cli('event', 'schema.updated', '--id', 'delivery-2', '--repair', expected=1)
        self.assertEqual(len(log.read_text().splitlines()), 1)

        source.write_text('ok')
        self.run_cli('check', 'schema')
        source.write_text('broken again')
        (self.project / 'repair-now').touch()
        self.run_cli('event', 'schema.updated', '--id', 'delivery-3', '--repair')
        self.assertEqual(source.read_text(), 'broken again')
        requests = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len(requests), 2)
        receipts = {receipt['delivery']: receipt for receipt in self.receipts()}
        self.assertEqual(requests[0]['argv'],
                         ['--ask-for-approval', 'never', 'exec', '--sandbox', 'workspace-write',
                          '--cd', receipts['delivery-1']['repair']['worktree'], '-'])
        self.assertIn('check schema', requests[0]['prompt'])
        self.assertEqual(len(receipts), 3)
        self.assertEqual(receipts['delivery-2']['repair']['state'], 'already-attempted')
        self.assertEqual(receipts['delivery-3']['recheck'], {'schema': 'PASS', 'support': 'PASS', 'client': 'PASS'})
        self.assertEqual(receipts['delivery-3']['repair']['state'], 'verified')
        self.run_cli('event', 'schema.updated', '--id', 'delivery-4', '--repair', expected=1)
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_watch_checks_changed_inputs_and_leaves_other_contracts_alone(self):
        self.declare('model', inputs=['model.txt'],
                     test=[sys.executable, '-c', 'from pathlib import Path; assert Path("model.txt").read_text() == "after"'])
        self.declare('report', requires=['model'])
        self.declare('other', inputs=['other.txt'])
        model = self.project / 'model.txt'
        model.write_text('before')
        (self.project / 'other.txt').write_text('unchanged')
        with subprocess.Popen(
            [*self.prefix, 'watch', '--interval', '0.05'],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'watch did not start')
                self.assertIn('Watching 2 contracts', process.stdout.readline())
                model.write_text('after')
                deadline = time.monotonic() + 5
                completed = []
                while not completed and time.monotonic() < deadline:
                    completed = [receipt for receipt in self.receipts() if receipt['state'] == 'completed']
                    if not completed:
                        time.sleep(0.05)
                self.assertEqual(len(completed), 1)
                receipt = completed[0]
                self.assertEqual(receipt['topic'], 'files.changed')
                self.assertEqual(receipt['changed_inputs'], {'model': ['model.txt']})
                self.assertEqual(receipt['results'], {'model': 'PASS', 'report': 'PASS'})
                self.assertNotIn('repair', receipt)
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
