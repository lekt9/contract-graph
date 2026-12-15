import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4


SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'


class CodexStop(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / 'source'
        self.project.mkdir()
        self.session = str(uuid4())
        self.transcript = self.root / 'events.jsonl'
        self.transcript.touch()
        self.inputs = self.project / 'src'
        self.inputs.mkdir()
        self.source = self.inputs / 'main'
        self.source.write_text('one')
        self.script = self.project / 'verify.sh'
        self.script.write_text('echo run >> runs\ntest ! -e fail\n')
        self.define('build', ['src/**'])
        self.define('docs', ['readme'])
        self.edit(self.source)

    def define(self, name, inputs, requires=()):
        file = self.project / '.contracts/regressions' / (name + '.json')
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(dict(claim=name, inputs=inputs, requires=requires,
                                        test=['sh', './verify.sh'])))

    def edit(self, path, kind='custom_tool_call'):
        payload = dict(type=kind, name='apply_patch', input=f'*** Update File: {path}\n')
        with self.transcript.open('a') as log:
            print(json.dumps(dict(type='response_item', payload=payload)), file=log)

    def stop(self, continuation=False, **extra):
        event = dict(hook_event_name='Stop', session_id=self.session, cwd=str(self.project),
                     transcript_path=str(self.transcript), stop_hook_active=continuation, **extra)
        run = subprocess.run([sys.executable, '-B', str(SCRIPTS / 'drive-hook.py'), '--codex'],
                             input=json.dumps(event), check=True, text=True, capture_output=True)
        self.assertEqual(run.stderr, '')
        return json.loads(run.stdout or '{}')

    def check(self, prompt, expected=0):
        command = shlex.split(prompt['reason'].splitlines()[-1])
        self.assertEqual(Path(command[1]), SCRIPTS / 'contract.py')
        run = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(run.returncode, expected, run.stdout + run.stderr)

    def settle(self):
        prompt = self.stop()
        self.assertEqual(prompt.get('decision'), 'block')
        self.check(prompt)
        self.assertEqual(self.stop(True), {})
        return prompt

    def test_read_only_follow_up(self):
        self.settle()
        self.edit('readme', 'custom_tool_call_output')
        for _ in range(3):
            self.assertEqual(self.stop(), {})
        self.assertEqual((self.project / 'runs').read_text(), 'run\n')

    def next_turn(self):
        with self.transcript.open('a') as log:
            for kind in ('task_complete', 'task_started'):
                print(json.dumps(dict(type='event_msg', payload=dict(type=kind))), file=log)

    def test_finished_history_is_not_new_work(self):
        self.next_turn()
        self.assertEqual(self.stop(), {})
        self.edit(self.source)
        self.settle()
        self.next_turn()
        self.assertEqual(self.stop(), {})
        self.source.write_text('external change')
        self.settle()

    def test_pending_check_survives_a_turn_boundary(self):
        self.assertIn('decision', self.stop())
        self.next_turn()
        self.assertIn('decision', self.stop())

    def test_changed_content_even_with_same_size_and_time(self):
        self.settle()
        stat = self.source.stat()
        self.source.write_text('two')
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.settle()
        added = self.inputs / 'new'
        added.write_text('new')
        self.settle()
        added.unlink()
        self.settle()
        self.script.write_text('exit 0\n')
        self.settle()
        self.define('build', ['src/**', 'other'])
        self.settle()

    def test_new_scope_and_prerequisite(self):
        self.define('unrelated', ['unrelated'])
        self.settle()
        self.edit('readme')
        self.assertTrue(self.settle()['reason'].endswith('check docs'))
        self.define('build', ['src/**'], ['docs'])
        self.settle()
        (self.project / 'readme').write_text('changed')
        self.assertIn('check build docs', self.stop()['reason'])

    def test_incomplete_failed_and_changed_while_running(self):
        prompt = self.stop()
        self.assertIn('decision', self.stop())
        self.check(prompt)
        self.source.write_text('newer')
        self.assertIn('decision', self.stop(True))
        self.settle()
        (self.project / 'fail').touch()
        self.check(prompt, expected=1)
        self.assertIn('decision', self.stop())

    def test_linked_worktree(self):
        def git(*args):
            subprocess.run(['git', *args], cwd=self.project, check=True, capture_output=True)
        git('init')
        git('add', '.')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-m', 'initial')
        sibling = self.root / 'other tree'
        git('worktree', 'add', '--detach', str(sibling))
        self.transcript.write_text('')
        self.edit(sibling / 'src/main')
        (sibling / 'src/main').write_text('different')
        self.assertIn(str(sibling), self.settle()['reason'])
        self.assertFalse((self.project / 'runs').exists())
        self.next_turn()
        self.assertEqual(self.stop(), {})
        (sibling / 'src/main').write_text('changed again')
        self.assertIn(str(sibling), self.settle()['reason'])
        self.edit(self.source)
        self.assertIn(str(self.project), self.settle()['reason'])
        self.assertTrue((self.project / 'runs').exists())

    def test_session_and_environment(self):
        self.settle()
        self.session = str(uuid4())
        self.settle()
        from unittest.mock import patch
        with patch.dict(os.environ, {'TEST_VARIANT': 'other'}):
            self.settle()


if __name__ == '__main__':
    unittest.main()
