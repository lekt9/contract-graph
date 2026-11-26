import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'


class ContractStatusline(unittest.TestCase):
    def test_footer_uses_displayed_thread_and_renders_blockers(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            runs = project / '.contract-runs'
            runs.mkdir()
            session = str(uuid4())
            events = [
                {'event': 'declared', 'id': 'aabbccdd', 'plan': 'Verify policy', 'action': 'true'},
                {'event': 'declared', 'id': 'eeff0011', 'plan': 'Release build', 'action': 'true'},
                {'event': 'judged', 'id': 'eeff0011', 'verdict': 'HOLD', 'blocked_by': ['aabbccdd']},
            ]
            (runs / f'{session}.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in events))

            def read_thread(thread):
                return {
                    'uri': 'ui://drive-contract/statusline',
                    '_meta': {'com.openai/codex-statusline-state': {
                        'thread': {'id': thread, 'workspace': {'cwd': directory},
                                   'model': {'display_name': 'Codex'}},
                    }},
                }

            requests = [
                {'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params}
                for i, (method, params) in enumerate([
                    ('tools/list', {}),
                    ('resources/read', read_thread(session)),
                    ('resources/read', read_thread(str(uuid4()))),
                ])
            ]
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / 'statusline.py')],
                input=''.join(json.dumps(request) + '\n' for request in requests),
                capture_output=True, text=True, check=True, timeout=10,
            )
            tools, active, empty = (json.loads(line)['result'] for line in result.stdout.splitlines())
            entrypoint = tools['tools'][0]['_meta']['openai/ui']['entrypoints'][0]
            self.assertEqual(entrypoint, {'type': 'statusline', 'resourceUri': 'ui://drive-contract/statusline'})
            tree = json.loads(active['contents'][0]['text'])
            self.assertEqual(tree['type'], 'row')
            self.assertIn('0/2', str(tree))
            self.assertIn('1 blocked', str(tree))
            self.assertIn('Verify policy', str(tree))
            self.assertIn('→', str(tree))
            self.assertIn('Release build', str(tree))
            self.assertIn('none declared', empty['contents'][0]['text'])
            self.assertNotIn('Release build', empty['contents'][0]['text'])


if __name__ == '__main__':
    unittest.main()
