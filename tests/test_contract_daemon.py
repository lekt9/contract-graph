import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class ContractDaemonTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.registry = self.project / '.contracts/regressions'
        self.registry.mkdir(parents=True)
        (self.project / '.gitignore').write_text('.contract-runs/\n__pycache__/\n')
        self.git('init', '-q')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.cli = [sys.executable, str(CLI), '--project', str(self.project)]
        self.env = dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'])

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.project, text=True).strip()

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def declare(self, name, code, **fields):
        (self.registry / f'{name}.json').write_text(json.dumps({
            'claim': f'{name} guarantee', 'test': [sys.executable, '-c', code], **fields,
        }))

    def run_cli(self, *args, expected=0):
        result = subprocess.run([*self.cli, *args], env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def deliveries(self):
        return json.loads(self.run_cli('daemon-status'))['deliveries']

    def fake_codex(self, code):
        path = self.root / 'codex'
        path.write_text(f'#!{sys.executable}\nimport sys\nfrom pathlib import Path\n'
                        'prompt = sys.stdin.read()\n' + code + '\n'
                        'print(\'{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":4}}\')\n')
        path.chmod(0o700)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            if value := predicate():
                return value
            time.sleep(.05)
        self.fail('Timed out waiting for a daemon receipt')

    def test_two_hunters_and_daemon_share_active_guarantees_and_upstream_evidence(self):
        self.declare('retired', 'raise AssertionError("old checkout policy should not run")',
                     scope='checkout', on=['checkout.updated'])
        self.run_cli('--codex', '--session', str(uuid4()), 'declare', 'Guests can purchase without an account',
                     '--name', 'guest-checkout', '--scope', 'checkout', '--supersedes', 'retired',
                     '--match-phrase', 'Anonymous cart checkout', '--repair-path', 'policy.txt',
                     '--input', 'policy.txt', '--cache', '--on', 'checkout.updated', '--test',
                     sys.executable, '-c', 'print(open("policy.txt").read())')
        self.declare('receipt',
                     'import json, os; source = json.loads(os.environ["CONTRACT_EVIDENCE_JSON"])["guest-checkout"]; '
                     'assert source["exit"] == 0 and source["output"].strip() == "guest"',
                     uses_evidence_from=['guest-checkout'], inputs=['fixture.txt'], cache=True)
        (self.project / 'policy.txt').write_text('guest')
        (self.project / 'fixture.txt').write_text('receipt')
        self.commit()

        self.assertIn('PASS receipt', self.run_cli('check'))
        (self.project / 'fixture.txt').write_text('changed')
        affected = self.run_cli('check', '--affected')
        self.assertIn('REUSED guest-checkout', affected)
        self.assertIn('PASS receipt', affected)
        history_path = self.project / '.contract-runs/check-results.json'
        history = json.loads(history_path.read_text())
        del history['guest-checkout']['observation']
        history_path.write_text(json.dumps(history))
        refreshed = self.run_cli('check', '--affected')
        self.assertIn('CHECK guest-checkout', refreshed)
        self.assertIn('PASS receipt', refreshed)
        self.assertIn('PASS receipt', self.run_cli('event', 'checkout.updated', '--id', 'direct'))
        self.assertIn('Wrap satisfied:', self.run_cli('--codex', '--session', str(uuid4()),
                                                      'wrap', 'Verify checkout', '--all-standing'))
        self.run_cli('enqueue', 'checkout.updated', '--id', 'integrated')
        self.run_cli('daemon', '--once')
        result, = self.deliveries()
        self.assertEqual({name: value['status'] for name, value in result['results'].items()},
                         {'guest-checkout': 'PASS', 'receipt': 'PASS'})

    def test_pins_the_delivery_and_routes_only_affected_contracts(self):
        self.declare('source', 'assert open("source").read() == "good"; print("schema: good")', on=['file.changed'])
        self.declare('client', 'import json, os; evidence = json.loads(os.environ["CONTRACT_EVIDENCE_JSON"]); '
                     'assert evidence["source"]["output"].strip() == "schema: good"', uses_evidence_from=['source'])
        self.declare('unrelated', 'raise AssertionError("should not run")')
        (self.project / 'source').write_text('good')
        revision = self.commit()
        first = self.run_cli('enqueue', 'file.changed', '--id', 'same')
        (self.project / 'source').write_text('bad')
        self.commit()
        self.assertEqual(self.run_cli('enqueue', 'file.changed', '--id', 'same'), first)
        self.run_cli('daemon', '--once')
        record, = self.deliveries()
        self.assertEqual(record['revision'], revision)
        self.assertFalse(record['current'])
        self.assertEqual({k: v['status'] for k, v in record['results'].items()}, {'source': 'PASS', 'client': 'PASS'})

    def test_verifies_a_scoped_patch_without_editing_the_source_checkout(self):
        self.declare('source', 'assert open("source").read() == "good"', on=['file.changed'], repair_paths=['source'])
        self.declare('client', 'assert open("source").read() == "good"', requires=['source'])
        (self.project / 'source').write_text('bad')
        self.commit()
        self.fake_codex('assert "neighbors" in prompt and "client" in prompt\n'
                        'Path("codedb.snapshot").write_bytes(b"generated")\nPath("source").write_text("good")')
        self.run_cli('enqueue', 'file.changed', '--id', 'first')
        self.run_cli('daemon', '--once', '--repair')
        record, = self.deliveries()
        self.assertEqual(record['repairs']['source']['changed'], ['source'])
        self.assertEqual(record['repairs']['source']['usage']['input_tokens'], 10)
        self.assertEqual({k: v['status'] for k, v in record['verification'].items()}, {'source': 'PASS', 'client': 'PASS'})
        self.assertIn('+good', (self.project / record['patch']).read_text())
        self.assertNotIn('codedb.snapshot', (self.project / record['patch']).read_text())
        self.assertEqual((self.project / 'source').read_text(), 'bad')
        self.fake_codex('assert \'"delivery": "first"\' in prompt and "+good" in prompt\n'
                        'Path("source").write_text("good")')
        self.run_cli('enqueue', 'file.changed', '--id', 'second')
        self.run_cli('daemon', '--once', '--repair')
        self.assertEqual(self.deliveries()[-1]['repairs']['source']['exit'], 0)
        (self.project / record['patch']).write_text('modified artifact marker')
        self.fake_codex('assert "modified artifact marker" not in prompt and "+good" in prompt\n'
                        'Path("source").write_text("good")')
        self.run_cli('enqueue', 'file.changed', '--id', 'third')
        self.run_cli('daemon', '--once', '--repair')
        self.assertEqual(self.deliveries()[-1]['repairs']['source']['exit'], 0)

    def test_refuses_out_of_scope_edits_and_does_not_publish_a_patch(self):
        self.declare('source', 'raise AssertionError("red witness")', on=['file.changed'], repair_paths=['source'])
        self.commit()
        self.fake_codex('Path(".contracts/regressions/source.json").write_text("{}")')
        self.run_cli('enqueue', 'file.changed', '--id', 'attack')
        self.run_cli('daemon', '--once', '--repair', expected=2)
        record, = self.deliveries()
        self.assertIn('outside its declared paths', record['error'])
        self.assertNotIn('patch', record)

    def test_a_tracked_codedb_snapshot_still_obeys_scope(self):
        self.declare('source', 'raise AssertionError("red witness")', on=['file.changed'], repair_paths=['source'])
        (self.project / 'codedb.snapshot').write_bytes(b'tracked data')
        self.commit()
        self.fake_codex('Path("codedb.snapshot").write_bytes(b"edited")')
        self.run_cli('enqueue', 'file.changed', '--id', 'tracked')
        self.run_cli('daemon', '--once', '--repair', expected=2)
        self.assertIn('outside its declared paths: codedb.snapshot', self.deliveries()[0]['error'])

    def test_restarts_without_repeating_a_recorded_upstream_check(self):
        upstream = self.root / 'upstream'
        downstream = self.root / 'downstream'
        self.declare('first', f'open({str(upstream)!r}, "a").write("checked\\n")', on=['file.changed'])
        self.declare('second', f'import time; open({str(downstream)!r}, "w").close(); time.sleep(.7)', requires=['first'])
        self.commit()
        self.run_cli('enqueue', 'file.changed', '--id', 'restart')
        process = subprocess.Popen([*self.cli, 'daemon', '--once'], env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.wait_for(downstream.exists)
            process.kill()
            process.wait(timeout=5)
            self.run_cli('daemon', '--once')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        self.assertEqual(upstream.read_text(), 'checked\n')
        self.assertEqual(self.deliveries()[0]['exit'], 0)

    def test_a_resident_daemon_watches_committed_revision_changes(self):
        self.declare('source', 'pass', on=['git.changed'])
        first = self.commit()
        process = subprocess.Popen([*self.cli, 'daemon', '--interval', '.05'], env=self.env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def completed():
                return [r for r in self.deliveries() if r['state'] == 'completed']

            self.wait_for(completed)
            (self.project / 'new-file').touch()
            second = self.commit()
            rows = self.wait_for(lambda: rows if len(rows := completed()) == 2 else None)
            self.assertEqual([r['revision'] for r in rows], [first, second])
            self.assertFalse(rows[0]['current'])
            self.assertTrue(rows[1]['current'])
        finally:
            process.terminate()
            process.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
