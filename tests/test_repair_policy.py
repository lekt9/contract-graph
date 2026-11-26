import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class RepairPolicy(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name).resolve()
        self.project = self.scratch / 'project'
        self.project.mkdir()
        self.calls = self.scratch / 'agent-calls'
        self.env = {**os.environ, 'PATH': f"{self.scratch}{os.pathsep}{os.environ['PATH']}"}
        self.git('init', '-q')
        self.write('.gitignore', '.contract-runs/\n')
        self.write('schema.txt', 'original')
        self.write('generated.txt', 'stale')
        self.write('verify.py',
                   'from pathlib import Path\n'
                   'assert Path("generated.txt").read_text() == Path("schema.txt").read_text()\n')
        self.write('generate.py',
                   'from pathlib import Path\n'
                   'Path("generated.txt").write_text(Path("schema.txt").read_text())\n')
        self.declare('generated', 'verify.py')
        self.agent('Path("generated.txt").write_text(Path("schema.txt").read_text())')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.project, text=True)

    def write(self, name, data):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def declare(self, name, test, **fields):
        self.write(f'.contracts/regressions/{name}.json', json.dumps({
            'claim': f'{name} is consistent', 'test': [sys.executable, test],
            'verifier_inputs': [test], 'on': ['api.changed'], **fields,
        }))

    def agent(self, action):
        launcher = self.scratch / 'codex'
        launcher.write_text(
            f'#!{sys.executable}\n'
            'from pathlib import Path\n'
            'import sys\n'
            'sys.stdin.read()\n'
            f'with Path({str(self.calls)!r}).open("a") as log: print("model", file=log)\n'
            + action + '\n'
        )
        launcher.chmod(0o700)

    def commit(self):
        self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'fixture')

    def cli(self, *args, expected=0):
        result = subprocess.run([sys.executable, str(CLI), '--project', str(self.project), *args],
                                env=self.env, text=True, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def event(self, delivery, *, expected=0):
        output = self.cli('event', 'api.changed', '--id', delivery, '--repair', expected=expected)
        receipts = self.project / '.contract-runs' / 'events'
        receipt = next(data for p in receipts.glob('*.json')
                       if (data := json.loads(p.read_text()))['delivery'] == delivery)
        return receipt, output

    def recover(self, text='original'):
        self.write('generated.txt', text)
        self.cli('check', 'generated')
        self.write('generated.txt', 'stale')

    def test_generator_produces_a_verified_patch_without_a_model(self):
        self.declare('generated', 'verify.py', repair=[sys.executable, 'generate.py'])
        self.commit()
        receipt, _ = self.event('drift')
        self.assertEqual(receipt['results'], {'generated': 'FAIL'})
        self.assertEqual(receipt['recheck'], {'generated': 'PASS'})
        self.assertEqual(receipt['repair']['method'], 'command')
        self.assertEqual(receipt['repair']['state'], 'verified')
        self.assertFalse(self.calls.exists())
        self.assertEqual((self.project / 'generated.txt').read_text(), 'stale')
        self.git('apply', '--check', receipt['repair']['patch'])

    def test_verified_repair_is_recalled_only_for_the_same_snapshot(self):
        self.declare('generated', 'verify.py', repair='recall')
        self.commit()
        first, _ = self.event('first')
        self.assertEqual(first['repair']['method'], 'agent')
        self.recover()
        second, _ = self.event('second')
        self.assertEqual(second['repair']['method'], 'recall')
        self.assertEqual(second['repair']['state'], 'verified')
        self.assertEqual(second['recheck'], {'generated': 'PASS'})
        self.assertEqual(self.calls.read_text().splitlines(), ['model'])
        self.assertIn('Already processed', self.event('second')[1])

        self.recover()
        self.write('schema.txt', 'new version')
        third, _ = self.event('changed')
        self.assertEqual(third['repair']['method'], 'agent')
        self.assertEqual(self.calls.read_text().splitlines(), ['model', 'model'])

    def test_review_boundary_blocks_dispatch_and_detects_a_candidate_regression(self):
        self.write('compat.py',
                   'from pathlib import Path\n'
                   'assert Path("schema.txt").read_text() == "original"\n')
        self.declare('compatible', 'compat.py', requires=['generated'], repair='review')
        self.declare('generated', 'verify.py', repair=[sys.executable, 'generate.py'])
        self.write('generate.py',
                   'from pathlib import Path\n'
                   'Path("schema.txt").write_text("breaking")\n'
                   'Path("generated.txt").write_text("breaking")\n')
        self.commit()
        receipt, _ = self.event('candidate', expected=1)
        self.assertEqual(receipt['results'], {'generated': 'FAIL', 'compatible': 'BLOCKED'})
        self.assertEqual(receipt['recheck'], {'generated': 'PASS', 'compatible': 'FAIL'})
        self.assertEqual(receipt['repair']['state'], 'review-required')
        self.assertNotIn('patch', receipt['repair'])

        self.recover()
        self.write('schema.txt', 'breaking')
        self.write('generated.txt', 'breaking')
        receipt, _ = self.event('review-first', expected=1)
        self.assertEqual(receipt['repair']['state'], 'review-required')
        self.assertFalse(self.calls.exists())

    def test_failed_deterministic_candidate_falls_back_from_a_clean_snapshot(self):
        self.write('generate.py',
                   'from pathlib import Path\n'
                   'Path("generated.txt").write_text("still broken")\n'
                   'Path("sidecar").touch()\n')
        self.agent('assert Path("generated.txt").read_text() == "stale"\n'
                   'assert not Path("sidecar").exists()\n'
                   'Path("generated.txt").write_text("original")')
        self.declare('generated', 'verify.py', repair=[sys.executable, 'generate.py'])
        self.commit()
        receipt, _ = self.event('fallback')
        self.assertEqual(receipt['repair']['method'], 'agent')
        self.assertEqual(receipt['repair']['history'][0]['state'], 'failed-verification')
        self.assertEqual(receipt['recheck'], {'generated': 'PASS'})
        self.assertEqual(self.calls.read_text().splitlines(), ['model'])

    def test_interrupted_job_stops_after_three_agent_starts(self):
        self.agent('import time\ntime.sleep(60)')
        self.commit()
        command = [sys.executable, str(CLI), '--project', str(self.project),
                   'event', 'api.changed', '--id', 'interrupted', '--repair']
        for attempt in range(1, 4):
            with subprocess.Popen(command, env=self.env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as process:
                try:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline and process.poll() is None:
                        if self.calls.exists() and len(self.calls.read_text().splitlines()) == attempt:
                            break
                        time.sleep(0.025)
                    else:
                        self.fail(f'Worker start {attempt} did not arrive')
                finally:
                    process.terminate()
                    self.assertEqual(process.wait(timeout=5), 130)
        receipt, _ = self.event('interrupted', expected=1)
        self.assertEqual(receipt['repair']['state'], 'attempt-limit')
        self.assertEqual(receipt['repair']['model_calls'], 3)
        self.assertEqual(self.calls.read_text().splitlines(), ['model'] * 3)


if __name__ == '__main__':
    unittest.main()
