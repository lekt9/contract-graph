import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import urlopen
from uuid import uuid4
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class ContractView(unittest.TestCase):
    def test_runs_show_live_event_receipts_and_outcomes(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            registry = project / '.contracts/regressions'
            registry.mkdir(parents=True)
            (registry / 'ready.json').write_text(json.dumps({
                'claim': 'The result is ready', 'on': ['result.ready'],
                'test': [sys.executable, '-c', 'from pathlib import Path; assert Path("ready").exists()'],
            }))
            prefix = [sys.executable, str(CLI), '--codex', '--project', directory]
            with subprocess.Popen([*prefix, 'view', '--tab', 'runs'], stdout=subprocess.PIPE, text=True) as server:
                try:
                    url = server.stdout.readline().strip()
                    self.assertTrue(url.endswith('/#runs'), url)
                    base = url.removesuffix('#runs')
                    self.assertIn('Workflow runs', self.fetch(base).decode())
                    self.assertEqual(json.loads(self.fetch(base + 'runs'))['runs'], [])
                    state = project / '.contract-runs'
                    state.mkdir(exist_ok=True)
                    preview = state / 'product-preview.json'
                    destination = 'http://127.0.0.1:4242/distribution/'
                    preview.write_text(json.dumps({'url': destination}))
                    for path in ['runs', 'graph']:
                        self.assertEqual(json.loads(self.fetch(base + path))['productPreview'], destination)
                    preview.write_text(json.dumps({'url': 'http://127.0.0.1:4242@example.com'}))
                    self.assertIsNone(json.loads(self.fetch(base + 'runs'))['productPreview'])

                    def deliver(topic, delivery, exit_code):
                        result = subprocess.run([*prefix, 'event', topic, '--id', delivery],
                                                capture_output=True, text=True, timeout=20)
                        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
                        return result.stdout

                    deliver('result.ready', 'first-delivery', 1)
                    (project / 'ready').touch()
                    deliver('result.ready', 'second-delivery', 0)
                    self.assertIn('Already processed', deliver('result.ready', 'second-delivery', 0))
                    deliver('unused.topic', 'third-delivery', 0)
                    runs = json.loads(self.fetch(base + 'runs'))['runs']
                    self.assertEqual([run['delivery'] for run in runs], ['third-delivery', 'second-delivery', 'first-delivery'])
                    self.assertEqual([run['outcome'] for run in runs], ['no-match', 'pass', 'fail'])
                    self.assertEqual(runs[1]['checks'], [{'name': 'ready', 'status': 'PASS'}])
                    self.assertEqual(runs[2]['checks'], [{'name': 'ready', 'status': 'FAIL'}])
                    self.assertTrue((project / runs[1]['receipt']).is_file())
                    with self.assertRaises(HTTPError) as no_token:
                        self.fetch(base.rsplit('/', 2)[0] + '/runs')
                    self.assertEqual(no_token.exception.code, 404)
                finally:
                    server.terminate()

    def test_view_reads_project_relationships_and_check_history(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            session = str(uuid4())
            prefix = [sys.executable, str(CLI), '--codex', '--project', directory, '--session', session]

            def run(*args, expected=0):
                result = subprocess.run([*prefix, *args], capture_output=True, text=True, timeout=35)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                return result.stdout

            def declare(claim, *args):
                return re.search(r'declared: ([a-f0-9]{8})', run('declare', claim, *args)).group(1)

            state = project / 'result'
            state.write_text('broken')
            test = [sys.executable, '-c', 'from pathlib import Path; assert Path("result").read_text() == "expected"']
            root = declare('The project result is available', '--action', 'sequence')
            unit = declare('Result is expected', '--parent', root, '--name', 'result', '--test', *test)
            flow = declare('The flow uses the result', '--parent', root,
                           '--name', 'flow', '--requires', 'result', '--test', *test)
            run('hold', flow, '--blocked-by', unit, '--reason', 'Wait for the unit test')
            run('corroborate', unit, flow)
            run('check', expected=1)

            server = subprocess.Popen([*prefix, 'view'], stdout=subprocess.PIPE, text=True)
            try:
                url = server.stdout.readline().strip()
                self.assertTrue(url.startswith('http://127.0.0.1:'), url)
                self.assertIn('Neuron map', self.fetch(url).decode())
                data = json.loads(self.fetch(url + 'graph'))
                self.assertEqual(data['session'], session)
                nodes = {node['id']: node for node in data['nodes']}
                self.assertEqual(nodes['test:result']['status'], 'fail')
                self.assertEqual(nodes['test:flow']['status'], 'blocked')
                self.assertEqual(nodes[f'task:{flow}']['status'], 'blocked')
                links = {(edge['source'], edge['target'], edge['kind']) for edge in data['edges']}
                self.assertIn(('test:result', 'test:flow', 'requires'), links)
                self.assertIn((f'task:{root}', f'task:{flow}', 'contains'), links)
                self.assertIn((f'task:{flow}', 'test:flow', 'verifies'), links)
                self.assertIn((f'task:{unit}', f'task:{flow}', 'blocks'), links)
                self.assertIn((*sorted((f'task:{unit}', f'task:{flow}')), 'corroborates'), links)

                state.write_text('expected')
                run('check')
                standing = json.loads(self.fetch(url + 'graph?session=standing'))
                self.assertEqual({node['id']: node['status'] for node in standing['nodes']},
                                 {'test:result': 'pass', 'test:flow': 'pass'})
                run('declare', 'The updated flow uses the result', '--name', 'updated-flow',
                    '--requires', 'result', '--supersedes', 'flow', '--unqualified', 'viewer fixture', '--test', *test)
                revised = json.loads(self.fetch(url + 'graph?session=standing'))
                statuses = {node['id']: node['status'] for node in revised['nodes']}
                self.assertEqual(statuses['test:flow'], 'superseded')
                self.assertEqual(statuses['test:updated-flow'], 'unchecked')
                links = {(edge['source'], edge['target'], edge['kind']) for edge in revised['edges']}
                self.assertIn(('test:updated-flow', 'test:flow', 'supersedes'), links)
                with self.assertRaises(HTTPError) as wrong_session:
                    self.fetch(url + f'graph?session={uuid4()}')
                self.assertEqual(wrong_session.exception.code, 400)
                with self.assertRaises(HTTPError) as no_token:
                    self.fetch(url.split('/', 3)[0] + '//' + url.split('/')[2] + '/graph')
                self.assertEqual(no_token.exception.code, 404)
                self.assertEqual(state.read_text(), 'expected')
            finally:
                server.terminate()
                server.wait(timeout=5)
                server.stdout.close()

    @staticmethod
    def fetch(url):
        with urlopen(url, timeout=5) as response:
            return response.read()


if __name__ == '__main__':
    unittest.main()
