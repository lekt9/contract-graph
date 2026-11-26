import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4


SCRIPTS = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts'


class ContractRegressions(unittest.TestCase):
    def setUp(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.project = Path(project.name).resolve()
        self.session = str(uuid4())
        self.behavior = self.project / 'result'
        self.behavior.write_text('expected\n')
        self.test = self.project / 'contract-test'
        self.test.write_text('#!/bin/sh\ntest "$(cat result)" = expected\n')
        self.test.chmod(0o755)

    def cli(self, *args, session=True):
        env = dict(os.environ)
        env.pop('CODEX_THREAD_ID', None)
        identity = ['--session', self.session] if session else []
        return subprocess.run(
            [sys.executable, str(SCRIPTS / 'contract.py'), '--codex', '--project',
             str(self.project), *identity, *args],
            env=env, capture_output=True, text=True,
        )

    def successful(self, *args, **kwargs):
        outcome = self.cli(*args, **kwargs)
        self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)
        return outcome.stdout

    def declare_contract(self, claim, *args):
        output = self.successful('declare', claim, *args)
        return re.search(r'declared: ([a-f0-9]{8})', output).group(1)

    def declare(self):
        return self.declare_contract('The project emits the expected result',
                                     '--name', 'expected-result', '--test', f'./{self.test.name}')

    def define(self, name, test, requires=()):
        path = self.project / '.contracts/regressions' / f'{name}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'claim': name, 'test': test, 'requires': list(requires)}))

    def stop(self, *, continuation=False):
        hook = subprocess.run(
            [sys.executable, str(SCRIPTS / 'drive-hook.py'), '--codex'],
            input=json.dumps({
                'hook_event_name': 'Stop',
                'cwd': str(self.project),
                'session_id': self.session,
                'stop_hook_active': continuation,
            }),
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(hook.stderr, '')
        return json.loads(hook.stdout) if hook.stdout else {}

    def test_declaration_requires_runnable_project_code(self):
        inline = self.cli('declare', 'Inline witness', '--action', 'true')
        self.assertEqual(inline.returncode, 2, inline.stdout + inline.stderr)
        self.assertIn('--test', inline.stderr)
        missing = self.cli('declare', 'Missing witness', '--name', 'missing', '--test')
        self.assertEqual(missing.returncode, 2, missing.stdout + missing.stderr)

        cid = self.declare()
        definition = self.project / '.contracts/regressions/expected-result.json'
        self.assertEqual(json.loads(definition.read_text()), {
            'claim': 'The project emits the expected result',
            'test': [f'./{self.test.name}'],
        })
        self.successful('iterate', cid)
        self.successful('mark', cid, '--proof', 'Project result matched expected')
        self.assertIn('PASS expected-result', self.successful('check', session=False))

    def test_closed_contract_drives_repair_in_a_fresh_session_until_removed(self):
        cid = self.declare()
        self.successful('arm', cid)
        self.successful('iterate', cid)
        self.successful('mark', cid, '--proof', 'Project result matched expected')
        self.behavior.write_text('regression\n')
        self.session = str(uuid4())

        prompt = self.stop()
        self.assertEqual(prompt['decision'], 'block')
        self.assertIn('Two Hunters | Verify', prompt['reason'])
        self.assertIn('check', prompt['reason'])
        # A hook can prompt the agent to check. It must never run project code itself.
        self.assertIn('check', self.stop(continuation=True)['reason'])
        red = self.cli('check')
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        self.assertIn('FAIL expected-result', red.stdout)
        repair = self.stop(continuation=True)
        self.assertEqual(repair['decision'], 'block')
        self.assertIn('expected-result', repair['reason'])
        self.assertIn('.contracts/regressions/expected-result.json', repair['reason'])
        self.behavior.write_text('expected\n')
        self.assertIn('PASS expected-result', self.successful('check'))
        self.assertEqual(self.stop(continuation=True), {})

        self.behavior.write_text('regression\n')
        self.assertEqual(self.cli('check').returncode, 1)
        self.successful('remove', 'expected-result')
        self.assertIn('No contract regressions', self.successful('check', session=False))
        self.assertEqual(self.stop(), {})

    def test_missing_registered_test_fails_until_contract_is_removed(self):
        cid = self.declare()
        self.successful('arm', cid)
        self.test.unlink()
        red = self.cli('check', session=False)
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        self.assertIn('FAIL expected-result', red.stdout)
        self.assertEqual(self.cli('iterate', cid).returncode, 1)
        self.successful('remove', 'expected-result')
        self.assertEqual(self.cli('iterate', cid).returncode, 2)
        self.successful('check', session=False)
        stopped = self.stop()
        self.assertNotIn('decision', stopped)
        self.assertIn('disarmed after removal', stopped['systemMessage'])

    def test_graph_runs_shared_prerequisites_once_and_blocks_failed_dependents(self):
        self.define('a-customer-flow', [sys.executable, '-c', 'print("customer-flow-ran")'], ['c-unit'])
        self.define('b-admin-flow', [sys.executable, '-c', 'print("admin-flow-ran")'], ['c-unit'])
        self.define('c-unit', ['./contract-test'])
        self.define('d-independent', [sys.executable, '-c', 'print("independent-ran")'])

        graph = self.successful('graph', 'a-customer-flow', 'b-admin-flow', session=False)
        self.assertEqual(graph.splitlines(), [
            'c-unit <- (none)', 'a-customer-flow <- c-unit', 'b-admin-flow <- c-unit',
        ])
        passed = self.successful('check', 'a-customer-flow', 'b-admin-flow', session=False)
        self.assertEqual(passed.count('PASS c-unit'), 1)
        self.assertIn('\ncustomer-flow-ran\n', passed)
        self.assertIn('\nadmin-flow-ran\n', passed)
        self.assertNotIn('independent-ran', passed)

        self.behavior.write_text('regression\n')
        failed = self.cli('check', session=False)
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn('FAIL c-unit', failed.stdout)
        self.assertIn('BLOCKED a-customer-flow', failed.stdout)
        self.assertIn('BLOCKED b-admin-flow', failed.stdout)
        self.assertNotIn('\ncustomer-flow-ran\n', failed.stdout)
        self.assertIn('\nindependent-ran\n', failed.stdout)
        removed = self.cli('remove', 'c-unit', session=False)
        self.assertEqual(removed.returncode, 2)
        self.assertIn('required by a-customer-flow, b-admin-flow', removed.stderr)

    def test_graph_rejects_missing_dependencies_and_cycles_before_running(self):
        self.define('a', ['./contract-test'], ['b'])
        missing = self.cli('check', session=False)
        self.assertEqual(missing.returncode, 2)
        self.assertIn('Unknown contract b required by a', missing.stderr)
        self.assertEqual(missing.stdout, '')
        self.define('b', ['./contract-test'], ['a'])
        cycle = self.cli('check', session=False)
        self.assertEqual(cycle.returncode, 2)
        self.assertIn('a -> b -> a', cycle.stderr)
        self.assertEqual(cycle.stdout, '')

    def test_sequence_closes_only_after_held_and_failed_children_pass(self):
        root = self.declare_contract('Checkout and confirmation pass', '--action', 'sequence')
        checkout = self.declare_contract('Checkout is available', '--name', 'checkout',
                                         '--parent', root, '--test', f'./{self.test.name}')
        confirmation = self.declare_contract('Checkout produces a confirmation', '--name', 'confirmation',
                                             '--parent', root, '--requires', 'checkout',
                                             '--test', f'./{self.test.name}')
        self.successful('arm', root)
        self.successful('hold', confirmation, '--blocked-by', checkout, '--reason', 'Checkout must pass first')
        self.successful('corroborate', checkout, confirmation)
        self.assertIn(f'Next ready contract is {checkout}', self.stop()['reason'])

        early = self.cli('mark', confirmation, '--proof', 'Attempt before checkout passes')
        self.assertEqual(early.returncode, 2, early.stdout + early.stderr)
        self.assertIn('still held', early.stderr)
        early_root = self.cli('iterate', root)
        self.assertEqual(early_root.returncode, 1, early_root.stdout + early_root.stderr)

        self.behavior.write_text('unavailable\n')
        failed = self.cli('iterate', checkout)
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        invalid = self.cli('mark', checkout, '--proof', 'Attempt after a failing check')
        self.assertEqual(invalid.returncode, 1, invalid.stdout + invalid.stderr)
        self.assertIn('passing result', invalid.stderr)

        self.behavior.write_text('expected\n')
        self.successful('iterate', checkout)
        self.successful('mark', checkout, '--proof', 'Checkout fixture passed')
        self.assertIn(f'Next ready contract is {confirmation}', self.stop()['reason'])
        self.successful('iterate', confirmation)
        self.successful('mark', confirmation, '--proof', 'Confirmation and prerequisite passed')
        self.successful('iterate', root)
        self.successful('mark', root, '--proof', 'Both child checks passed')
        self.assertIn(f'[satisfied] {root}', self.successful('status', root))

    def test_reference_waits_for_source_and_satisfied_inhibitor_blocks_mark(self):
        source = self.declare()
        reference = self.declare_contract('Reuse verified checkout evidence', '--action', f'contract:{source}')
        before_source = self.cli('iterate', reference)
        self.assertEqual(before_source.returncode, 1, before_source.stdout + before_source.stderr)
        self.successful('iterate', source)
        self.successful('mark', source, '--proof', 'The source fixture passed')
        self.successful('iterate', reference)
        self.successful('mark', reference, '--proof', 'Referenced evidence was satisfied')

        alternative = self.declare_contract('Alternative checkout', '--name', 'alternative',
                                            '--test', f'./{self.test.name}')
        decision = self.declare_contract('Accept the checkout policy', '--name', 'decision',
                                         '--inhibits', alternative, '--test', f'./{self.test.name}')
        self.successful('iterate', decision)
        self.successful('mark', decision, '--proof', 'The checkout decision passed')
        self.successful('iterate', alternative)
        inhibited = self.cli('mark', alternative, '--proof', 'Attempt to mark an inhibited contract')
        self.assertEqual(inhibited.returncode, 1, inhibited.stdout + inhibited.stderr)
        self.assertIn('inhibit', (inhibited.stdout + inhibited.stderr).lower())

    def test_wrap_runs_selected_standing_checks_and_resumes_after_failure(self):
        self.define('checkout', ['./contract-test'])
        self.define('confirmation', ['./contract-test'], ['checkout'])
        self.define('unrelated', [sys.executable, '-c', 'raise SystemExit(1)'])
        self.behavior.write_text('unavailable\n')
        first = self.cli('wrap', 'Verify the checkout flow', '--standing', 'confirmation')
        output = first.stdout + first.stderr
        self.assertEqual(first.returncode, 1, output)
        root = re.search(r'Wrap root: ([a-f0-9]{8})', output).group(1)
        self.assertNotIn('[satisfied] ' + root, self.successful('status', root))

        self.behavior.write_text('expected\n')
        self.successful('resolve', root)
        self.assertIn('[satisfied] ' + root, self.successful('status', root))
        results = json.loads((self.project / '.contract-runs/check-results.json').read_text())
        self.assertEqual(set(results), {'checkout', 'confirmation'})
        self.assertTrue(all(entry['status'] == 'PASS' for entry in results.values()))

        all_checks = self.cli('wrap', 'Verify every standing contract', '--all-standing')
        self.assertEqual(all_checks.returncode, 1, all_checks.stdout + all_checks.stderr)
        full_results = json.loads((self.project / '.contract-runs/check-results.json').read_text())
        self.assertEqual(full_results['unrelated']['status'], 'FAIL')

    def test_wrap_requires_explicit_session_evidence_and_validates_before_declaring(self):
        source = self.declare()
        unknown = self.cli('wrap', 'Invalid wrapper', '--ref', '00000000')
        self.assertEqual(unknown.returncode, 2, unknown.stdout + unknown.stderr)
        self.assertNotIn('Wrap root:', unknown.stdout)
        wrapped = self.cli('wrap', 'Verify prepared evidence', '--ref', source)
        self.assertEqual(wrapped.returncode, 1, wrapped.stdout + wrapped.stderr)
        root = re.search(r'Wrap root: ([a-f0-9]{8})', wrapped.stdout).group(1)
        self.assertNotIn('[satisfied] ' + source, self.successful('status', source))

        self.successful('iterate', source)
        self.successful('mark', source, '--proof', 'The fixture passed')
        self.successful('resolve', root)
        self.assertIn('[satisfied] ' + root, self.successful('status', root))


if __name__ == '__main__':
    unittest.main()
