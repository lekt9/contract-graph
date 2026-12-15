import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'
sys.path.insert(0, str(SCRIPTS))
from codex_writes import projects
from drive_session import Run
from regressions import load
from stop_receipts import fingerprints


class CodexWrites(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.project = self.home / 'shared'
        self.task = self.home / 'task with spaces'
        self.project.mkdir()
        self.session = str(uuid4())
        self.log = self.home / 'events.jsonl'
        self.event = dict(cwd=str(self.project), session_id=self.session, transcript_path=str(self.log))

    def linked(self):
        def git(*args):
            subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args], cwd=self.project,
                           check=True, capture_output=True)

        git('init')
        (self.project / 'app.py').write_text('original')
        git('add', 'app.py')
        git('-c', 'user.name=Test', '-c', 'user.email=test@example.org', 'commit', '-m', 'initial')
        git('worktree', 'add', '--detach', str(self.task))

    def record(self, kind='response_item', **payload):
        with self.log.open('a') as stream:
            print(json.dumps(dict(type=kind, payload=payload)), file=stream)

    def test_only_edit_inputs_in_linked_worktrees(self):
        self.linked()
        self.record(type='custom_tool_call', name='apply_patch',
                    input=f'*** Begin Patch\n*** Update File: {self.task}/app.py\n*** End Patch')
        self.record(type='custom_tool_call_output', output='*** Update File: output.py')
        self.record(type='message', role='user', content='*** Add File: question.py')
        self.event['touched_files'] = ['local.py', str(self.home / 'unrelated.py')]
        self.assertEqual(projects(self.project, self.event),
                         {self.project: {'local.py'}, self.task: {'app.py'}})

    def test_turn_cwd_scopes_relative_patch_and_both_sides_of_move(self):
        self.linked()
        self.record('turn_context', cwd=str(self.task))
        self.record(type='custom_tool_call', name='apply_patch',
                    input='*** Update File: app.py\n*** Move to: renamed.py')
        self.record('turn_context', cwd=str(self.project))
        self.record(type='custom_tool_call', name='exec', input='patch(`*** Delete File: obsolete.py\n`)')
        self.assertEqual(projects(self.project, self.event),
                         {self.project: {'obsolete.py'}, self.task: {'app.py', 'renamed.py'}})

    def test_wrapped_relative_patch_follows_this_sessions_changed_task_only(self):
        self.linked()
        (self.task / 'app.py').write_text('new')
        self.record(type='custom_tool_call', name='exec', input='patch(`*** Update File: app.py\n`)')
        tasks = self.home / '.local/state/work-checkpoints/tasks'
        tasks.mkdir(parents=True)
        record = tasks / f'{self.task.name}.json'
        info = dict(path=str(self.task), repo=str(self.project / '.git'), owner='other')
        with patch.dict('os.environ', HOME=str(self.home)):
            record.write_text(json.dumps(info))
            self.assertEqual(projects(self.project, self.event), {self.project: {'app.py'}})
            info['owner'] = hashlib.sha256(self.session.encode()).hexdigest()[:20]
            record.write_text(json.dumps(info))
            self.assertEqual(projects(self.project, self.event), {self.project: set(), self.task: {'app.py'}})
            (self.project / 'app.py').write_text('local')
            self.assertEqual(projects(self.project, self.event), {self.project: {'app.py'}, self.task: {'app.py'}})

    def test_legacy_tool_use_without_git(self):
        self.log.write_text(json.dumps({'message': {'content': [
            {'type': 'tool_use', 'name': 'Write', 'input': {'file_path': 'app.py'}}]}}))
        self.assertEqual(projects(self.project, self.event), {self.project: {'app.py'}})
        self.log.unlink()
        self.assertEqual(projects(self.project, self.event), {self.project: set()})

    def test_relative_edit_in_an_owned_task_from_a_separate_repository(self):
        self.linked()
        self.record(type='custom_tool_call', name='exec', input='patch(`*** Update File: app.py\n`)')
        (self.task / 'app.py').write_text('updated')
        unrelated = self.home / 'other'
        unrelated.mkdir()
        self.event['cwd'] = str(unrelated)
        tasks = self.home / '.local/state/work-checkpoints/tasks'
        tasks.mkdir(parents=True)
        target = tasks / (self.task.name + '.json')
        info = dict(path=str(self.task), repo=str(self.project / '.git'), id=self.task.name,
                    owner=hashlib.sha256(self.session.encode()).hexdigest()[:20])
        target.write_text(json.dumps(info))
        with patch.dict(os.environ, HOME=str(self.home)):
            self.assertEqual(projects(unrelated, self.event), {unrelated: {'app.py'}})
            subprocess.run(['git', 'worktree', 'lock', '--reason', 'work-task ' + self.task.name,
                            str(self.task)], cwd=self.project, check=True)
            relocated = set()
            self.assertEqual(projects(unrelated, self.event, relocated=relocated),
                             {unrelated: set(), self.task: {'app.py'}})
            self.assertEqual(relocated, {'app.py'})
            (unrelated / 'app.py').write_text('local')
            self.assertEqual(projects(unrelated, self.event), {unrelated: {'app.py'}, self.task: {'app.py'}})
            target.write_text(json.dumps(dict(info, owner='other')))
            self.assertEqual(projects(unrelated, self.event), {unrelated: {'app.py'}})

    def test_invalid_sibling_cannot_drop_a_local_request(self):
        self.linked()
        for tree in (self.project, self.task):
            directory = tree / '.contracts/regressions'
            directory.mkdir(parents=True)
            definition = dict(claim='check', inputs=['app.py'], test=['true'])
            (directory / 'test.json').write_text(json.dumps(definition) if tree == self.project else '{')
        event = dict(self.event, hook_event_name='Stop',
                     touched_files=[str(tree / 'app.py') for tree in (self.project, self.task)])
        result = subprocess.run([sys.executable, str(SCRIPTS / 'drive-hook.py'), '--codex'],
                                input=json.dumps(event), capture_output=True, text=True, check=True)
        reply = json.loads(result.stdout or '{}')
        self.assertEqual(reply.get('decision'), 'block')
        self.assertIn(str(self.project), reply['reason'])
        self.assertIn(str(self.task), reply['systemMessage'])

    def test_bare_recursive_pattern_does_not_hide_changes(self):
        directory = self.project / '.contracts/regressions'
        directory.mkdir(parents=True)
        (directory / 'all.json').write_text(json.dumps(dict(claim='all', inputs=['**'], test=['true'])))
        contracts = load(self.project)
        with patch.dict('os.environ'):
            run = Run(self.project, self.session, codex=True)
            file = self.project / 'new'
            before = fingerprints(run, contracts, {'all'})['all']
            file.write_text('changed')
            after = fingerprints(run, contracts, {'all'})['all']
            self.assertTrue(before is None or before != after)

    def test_explicit_check_runs_and_refreshes_a_prior_pass(self):
        directory = self.project / '.contracts/regressions'
        directory.mkdir(parents=True)
        (directory / 'app.json').write_text(json.dumps(dict(claim='app', inputs=['app.py'], test=['true'])))
        (self.project / 'app.py').touch()
        event = dict(self.event, hook_event_name='Stop', touched_files=['app.py'])
        hook = [sys.executable, str(SCRIPTS / 'drive-hook.py'), '--codex']
        check = [sys.executable, str(SCRIPTS / 'contract.py'), '--codex', '--project', str(self.project),
                 '--session', self.session, 'check', 'app']
        def stop():
            result = subprocess.run(hook, input=json.dumps(event), capture_output=True, text=True, check=True)
            self.assertFalse(result.stderr)
            return json.loads(result.stdout or '{}')
        self.assertEqual(stop()['decision'], 'block')
        for continuation in (True, False):
            output = subprocess.check_output(check, text=True)
            self.assertIn('CHECK app', output)
            event['stop_hook_active'] = continuation
            self.assertEqual(stop(), {})
        with patch.dict(os.environ, CODEX_TOOL_CALL_ID='new-call', CODEX_TURN_ID='new-turn'):
            self.assertEqual(stop(), {})

    def test_message_text_does_not_create_an_edit(self):
        self.log.write_text(json.dumps({'role': 'user', 'content': '*** Add File: app.py'}))
        self.assertEqual(projects(self.project, self.event), {self.project: set()})

    def test_escaped_patch_header_and_bad_record(self):
        self.record(type='custom_tool_call', name='exec', input=r'patch("*** Add File: app.py\n+test")')
        self.record(type='custom_tool_call', name='apply_patch', input='*** Update File: bad\0file')
        self.assertEqual(projects(self.project, self.event), {self.project: {'app.py'}})

    def test_wrapped_edit_stays_in_the_reviewed_task_after_commit(self):
        self.linked()
        self.record(type='custom_tool_call', name='exec', input='patch(`*** Update File: app.py\n`)')
        tasks = self.home / '.local/state/work-checkpoints/tasks'
        tasks.mkdir(parents=True)
        (self.task / 'app.py').write_text('new')
        subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.org', 'commit', '-am', 'task change'],
                       check=True, cwd=self.task, capture_output=True)
        commit, base = subprocess.check_output(['git', 'rev-parse', 'HEAD', 'HEAD^'], cwd=self.task,
                                               text=True).splitlines()
        info = dict(path=str(self.task), repo=str(self.project / '.git'), base=base, commit=commit,
                    owner=hashlib.sha256(self.session.encode()).hexdigest()[:20])
        (tasks / f'{self.task.name}.json').write_text(json.dumps(info))
        with patch.dict('os.environ', HOME=str(self.home)):
            self.assertEqual(projects(self.project, self.event), {self.project: set(), self.task: {'app.py'}})
