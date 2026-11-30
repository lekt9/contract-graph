import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class SemanticIntake(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)
        self.registry = self.project / '.contracts/regressions'
        self.registry.mkdir(parents=True)
        self.session = str(uuid4())

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, str(CLI), '--codex', '--project', str(self.project),
             '--session', self.session, *args], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def define(self, name, claim=None, exit_code=0, **fields):
        path = self.registry / f'{name}.json'
        path.write_text(json.dumps({
            'claim': claim or name,
            'test': [sys.executable, '-c', f'raise SystemExit({exit_code})'],
            **fields,
        }))

    def test_match_ranks_paraphrases_and_caches_only_exact_embedding_inputs(self):
        self.define('checkout', 'Guests can buy without an account', scope='digital')
        self.define('receipt', 'Email a receipt', scope='digital')
        self.define('subscription', 'Guests can buy without an account', scope='subscriptions')
        adapter = self.project / 'embed.py'
        log = self.project / 'embedded.jsonl'
        adapter.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "texts = json.load(sys.stdin)\n"
            "with Path(sys.argv[1]).open('a') as log:\n"
            "    print(json.dumps(texts), file=log)\n"
            "print(json.dumps([[0, 1] if 'receipt' in t else [1, 0] for t in texts]))\n"
        )
        args = ['match', 'Visitors may purchase anonymously', '--scope', 'digital',
                '--model', 'fixture-v1', '--embed', sys.executable, str(adapter), str(log)]
        definitions = {path.name: path.read_bytes() for path in self.registry.iterdir()}
        first = self.cli(*args)
        self.assertEqual([match['name'] for match in json.loads(first)], ['checkout', 'receipt'])
        self.assertEqual(self.cli(*args), first)
        self.assertEqual(len(log.read_text().splitlines()), 1)
        self.assertEqual({path.name: path.read_bytes() for path in self.registry.iterdir()}, definitions)

        self.define('receipt', 'Email a receipt after payment', scope='digital')
        self.cli(*args)
        self.assertEqual(json.loads(log.read_text().splitlines()[-1]), ['Email a receipt after payment'])
        args[5] = 'fixture-v2'
        self.cli(*args)
        self.assertEqual(len(json.loads(log.read_text().splitlines()[-1])), 3)

    def test_explicit_supersession_preserves_history_and_runs_only_active_contract(self):
        self.define('old', 'Require an account', 1, scope='digital', on=['checkout.updated'])
        self.assertIn('FAIL old', self.cli('check', code=1))
        self.cli('declare', 'Allow guest checkout', '--name', 'new', '--scope', 'digital',
                 '--source', 'issue:42', '--supersedes', 'old', '--on', 'checkout.updated',
                 '--unqualified', 'supersession fixture', '--test', sys.executable, '-c', 'pass')
        self.assertTrue((self.registry / 'old.json').is_file())
        self.assertEqual(json.loads((self.registry / 'new.json').read_text())['sources'], ['issue:42'])
        self.assertIn('[supersedes: old]', self.cli('graph'))
        self.assertNotIn('CHECK old', self.cli('check'))
        self.assertIn('PASS new', self.cli('event', 'checkout.updated'))
        self.assertIn('old was superseded by new', self.cli('check', 'old', code=2))
        self.assertIn('part of a supersession chain', self.cli('remove', 'new', code=2))

    def test_supersession_rejects_stale_dependencies_ambiguous_owners_and_cycles(self):
        self.define('old', scope='digital')
        self.define('new', scope='digital', supersedes=['old'])
        self.define('dependent', requires=['old'])
        self.assertIn('requires superseded contract old', self.cli('check', code=2))
        self.define('dependent', requires=['new'])
        self.assertIn('PASS dependent', self.cli('check'))
        self.define('other', scope='subscriptions', supersedes=['old'])
        self.assertIn('must have the same scope', self.cli('check', code=2))
        self.define('other', scope='digital', supersedes=['old'])
        self.assertIn('multiple replacements', self.cli('check', code=2))
        self.define('other', scope='digital', supersedes=['new'])
        self.define('old', scope='digital', supersedes=['other'])
        self.assertIn('supersession cycle', self.cli('check', code=2))

    def test_prompt_hook_surfaces_only_relevant_candidates_when_enabled(self):
        program = '''
import json
import runpy
import sys
from unittest.mock import patch

hook = runpy.run_path(sys.argv[1])['handle']
event = json.load(sys.stdin)
with patch('semantic_intake.match', return_value=[
    {'name': 'checkout', 'similarity': 0.65},
    {'name': 'receipt', 'similarity': 0.30},
]) as lookup:
    hook(event)
    assert lookup.call_count == int(event['enabled'])
'''
        for enabled in (False, True):
            result = subprocess.run(
                [sys.executable, '-c', program, str(CLI.with_name('drive-hook.py'))],
                cwd=CLI.parent, text=True, capture_output=True,
                env=dict(os.environ, HOME=str(self.project), MEMORY_INDEX_API_KEY='test-key' if enabled else ''),
                input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'cwd': str(self.project),
                                  'prompt': 'Visitors may pay without an account', 'enabled': enabled}),
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            if not enabled:
                self.assertEqual(result.stdout, '')
                continue
            output = json.loads(result.stdout)['hookSpecificOutput']
            self.assertEqual(output['hookEventName'], 'UserPromptSubmit')
            self.assertIn('Standing contracts that may apply', output['additionalContext'])
            self.assertIn('.contracts/regressions/checkout.json', output['additionalContext'])
            self.assertNotIn('receipt', output['additionalContext'])

    def test_prompt_hook_uses_private_key_file_without_environment(self):
        key = self.project / '.config/contract-graph/memory-index-api-key'
        key.parent.mkdir(parents=True)
        key.write_text('fixture-key')
        key.chmod(0o600)
        # Reported missing prompt matches when Codex had no inherited Memory Index key.
        program = 'from embed_memory_index import memory_index_key; assert memory_index_key() == "fixture-key"'
        args = [sys.executable, '-c', program]
        env = dict(os.environ, HOME=str(self.project), MEMORY_INDEX_API_KEY='')
        accepted = subprocess.run(args, cwd=CLI.parent, env=env, capture_output=True, text=True)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        key.chmod(0o644)
        rejected = subprocess.run(args, cwd=CLI.parent, env=env, capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Expected a private key file', rejected.stderr)

    def test_prompt_hook_points_a_rule_case_at_its_rule_file(self):
        rule = self.project / '.contracts/rules/flow.json'
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_text(json.dumps({'cases': ['guest'], 'claim': 'A {case} can check out', 'test': ['true']}))
        program = '''
import json
import runpy
import sys
from unittest.mock import patch

hook = runpy.run_path(sys.argv[1])['handle']
with patch('semantic_intake.match', return_value=[{'name': 'flow-guest', 'similarity': 0.7}]):
    hook(json.load(sys.stdin))
'''
        result = subprocess.run(
            [sys.executable, '-c', program, str(CLI.with_name('drive-hook.py'))], cwd=CLI.parent, text=True,
            capture_output=True, env=dict(os.environ, HOME=str(self.project), MEMORY_INDEX_API_KEY='test-key'),
            input=json.dumps({'hook_event_name': 'UserPromptSubmit', 'cwd': str(self.project),
                              'prompt': 'Let a guest check out'}))
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('.contracts/rules/flow.json', context)
        self.assertNotIn('.contracts/regressions/flow-guest.json', context)

    def test_the_memory_index_address_comes_from_a_private_config_file_unless_set(self):
        config = self.project / '.config/contract-graph/memory-index-url'
        config.parent.mkdir(parents=True, exist_ok=True)
        program = 'from embed_memory_index import memory_index_url; print(memory_index_url())'
        def address(**env):
            done = subprocess.run([sys.executable, '-c', program], cwd=CLI.parent, capture_output=True, text=True,
                                  env={**{k: v for k, v in os.environ.items() if k != 'MEMORY_INDEX_URL'},
                                       'HOME': str(self.project), **env})
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout.strip()
        self.assertEqual(address(), 'http://127.0.0.1:8082')
        config.write_text('http://127.0.0.1:18082/\n')
        self.assertEqual(address(), 'http://127.0.0.1:18082')
        self.assertEqual(address(MEMORY_INDEX_URL='http://127.0.0.1:9000'), 'http://127.0.0.1:9000')
