import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'
PLUGIN = SCRIPTS.parent


class AgyAdapter(unittest.TestCase):
    """The Antigravity adapter, driven with agy's own payload shapes (hookEventName, conversationId, toolCall)."""

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve() / 'repo'
        (self.project / '.git').mkdir(parents=True)
        self.definitions = self.project / '.contracts/regressions'
        self.definitions.mkdir(parents=True)
        self.state = Path(scratch.name) / 'agy-state'
        self.conversation = str(uuid4())

    def define(self, name, test, **fields):
        (self.definitions / f'{name}.json').write_text(json.dumps({'claim': name, 'test': test, **fields}))

    def hook(self, payload):
        env = dict(os.environ, DRIVE_CONTRACT_SESSION_DIR=str(self.state))
        env.pop('CLAUDE_PROJECT_DIR', None)
        done = subprocess.run([sys.executable, '-B', './scripts/agy-hook.py'], cwd=PLUGIN, env=env,
                              input=json.dumps({'conversationId': self.conversation, 'cwd': str(self.project),
                                                'workspacePaths': [str(self.project)], **payload}),
                              capture_output=True, text=True, check=True)
        self.assertEqual(done.stderr, '')
        return json.loads(done.stdout)

    def edit(self, path, tool='replace_file_content'):
        return self.hook({'hookEventName': 'PostToolUse',
                          'toolCall': {'id': 't1', 'name': tool, 'args': {'TargetFile': str(self.project / path)}}})

    def stop(self, continuation=False):
        return self.hook({'hookEventName': 'Stop', 'terminationReason': 'NO_TOOL_CALL',
                          'continuationActive': continuation})

    def test_hooks_json_is_agys_flat_format_with_every_edit_tool(self):
        hooks = json.loads((PLUGIN / 'hooks.json').read_text())['drive-contract']
        for event in ('SessionStart', 'Stop'):
            self.assertEqual(hooks[event][0]['command'], 'python3 -B ./scripts/agy-hook.py')
        matcher = hooks['PostToolUse'][0]['matcher']
        for tool in ('run_command', 'edit_file', 'write_file', 'replace_file_content',
                     'multi_replace_file_content', 'write_to_file'):
            self.assertRegex(tool, matcher)

    def test_a_conversation_that_edited_nothing_a_contract_reads_stops_freely(self):
        self.define('reads-result', [sys.executable, '-c', 'raise SystemExit(1)'], inputs=['result'])
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.edit('notes.md'), {})
        self.assertEqual(self.stop(), {})

    def test_editing_an_input_holds_the_conversation_until_the_named_check_passes(self):
        result = self.project / 'result'
        result.write_text('bad')
        self.define('reads-result', [sys.executable, '-c', 'import pathlib; assert pathlib.Path("result").read_text() == "ok"'],
                    inputs=['result'])
        self.define('elsewhere', [sys.executable, '-c', 'raise SystemExit(1)'], inputs=['other.txt'])
        self.edit('result', tool='write_to_file')
        held = self.stop()
        self.assertEqual(held['decision'], 'continue')
        self.assertIn('check reads-result', held['reason'])
        self.assertNotIn('elsewhere', held['reason'])
        result.write_text('ok')
        command = held['reason'].splitlines()[-1]
        subprocess.run(command, shell=True, check=True, capture_output=True)
        self.assertEqual(self.stop(continuation=True), {})

    def test_session_start_injects_the_monitor_report_as_a_system_message(self):
        self.define('ci-green', [sys.executable, '-c', 'raise SystemExit(1)'], on=['contract.tick'])
        subprocess.run([sys.executable, str(SCRIPTS / 'contract.py'), '--project', str(self.project),
                        'tick', '--every', '600'], capture_output=True)
        started = self.hook({'hookEventName': 'SessionStart'})
        message = started['injectSteps'][0]['systemMessage']['systemMessage']
        self.assertIn('ci-green: FAIL', message)
        self.assertEqual(self.hook({'hookEventName': 'SessionStart'}), {})


class WitnessPlans(unittest.TestCase):
    def test_plan_generates_witnesses_for_non_build_work_and_role_round_trips(self):
        sys.path.insert(0, str(SCRIPTS))
        import regressions
        import witness_plan
        derived = witness_plan.derive_witness_plan('research how competitors price agent APIs')
        self.assertNotEqual(derived['kind'], 'build')
        self.assertTrue(derived['witnesses'])
        contract = regressions.parse_contract('x', {'claim': 'c', 'test': ['true'], 'role': 'source', 'against': 'root'})
        self.assertEqual((contract.role, contract.against), ('source', 'root'))
        self.assertEqual(contract.definition()['role'], 'source')
        with self.assertRaises(ValueError):
            regressions.parse_contract('x', {'claim': 'c', 'test': ['true'], 'role': 'nonsense'})


if __name__ == '__main__':
    unittest.main()
