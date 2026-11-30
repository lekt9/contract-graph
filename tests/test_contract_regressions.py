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
        """Declare through the CLI; a standing test gets a control that breaks the fixture, so it qualifies."""
        args = list(args)
        if '--test' in args and not {'--control', '--unqualified'} & set(args):
            at = args.index('--test')
            args[at:at] = ['--control', 'echo wrong > result']
        output = self.successful('declare', claim, *args)
        return re.search(r'declared: ([a-f0-9]{8})', output).group(1)

    def declare(self, *inputs):
        output = self.successful('declare', 'The project emits the expected result',
                                 '--name', 'expected-result',
                                 *(word for path in inputs for word in ('--input', path)),
                                 '--control', 'echo wrong > result',
                                 '--test', f'./{self.test.name}')
        return re.search(r'declared: ([a-f0-9]{8})', output).group(1)

    def define(self, name, test, requires=(), inputs=(), **fields):
        path = self.project / '.contracts/regressions' / f'{name}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        definition = {'claim': name, 'test': test, 'requires': list(requires), **fields}
        if inputs:
            definition['inputs'] = list(inputs)
        path.write_text(json.dumps(definition))

    def edited(self, *paths, tool='Edit'):
        """Record in this session's transcript that it wrote these project files, as Claude Code logs a tool use."""
        transcript = self.project.parent / f'{self.project.name}-{self.session}.jsonl'
        self.addCleanup(transcript.unlink, missing_ok=True)
        with transcript.open('a') as log:
            for path in paths:
                arguments = ({'command': f'echo x > {path}'} if tool == 'Bash'
                             else {'file_path': str(self.project / path)})
                log.write(json.dumps({'cwd': str(self.project), 'message': {'content': [
                    {'type': 'tool_use', 'id': str(uuid4()), 'name': tool, 'input': arguments}]}}) + '\n')

    def stop(self, *, continuation=False):
        transcript = self.project.parent / f'{self.project.name}-{self.session}.jsonl'
        hook = subprocess.run(
            [sys.executable, str(SCRIPTS / 'drive-hook.py'), '--codex'],
            input=json.dumps({
                'hook_event_name': 'Stop',
                'cwd': str(self.project),
                'session_id': self.session,
                'transcript_path': str(transcript),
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
        saved = json.loads(definition.read_text())
        self.assertEqual(saved['qualified']['by'], 'control')
        self.assertEqual(saved['qualified']['control'], 'echo wrong > result')
        self.assertEqual({key: saved[key] for key in ('claim', 'test')}, {
            'claim': 'The project emits the expected result',
            'test': [f'./{self.test.name}'],
        })
        self.successful('iterate', cid)
        self.successful('mark', cid, '--proof', 'Matched: PASS expected-result exit 0')
        self.assertIn('PASS expected-result', self.successful('check', session=False))

    def test_closed_contract_drives_repair_in_a_fresh_session_that_wrote_its_inputs_until_removed(self):
        cid = self.declare('result')
        self.successful('arm', cid)
        self.successful('iterate', cid)
        self.successful('mark', cid, '--proof', 'PASS expected-result exit 0')
        self.behavior.write_text('regression\n')
        self.session = str(uuid4())
        self.edited('result')

        prompt = self.stop()
        self.assertEqual(prompt['decision'], 'block')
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

    def test_a_session_that_wrote_nothing_a_contract_reads_is_never_held(self):
        self.define('reads-result', ['./contract-test'], inputs=['result'])
        self.define('watches-ci', [sys.executable, '-c', 'raise SystemExit(1)'])
        self.assertEqual(self.cli('check', session=False).returncode, 1)
        # Nothing written at all, then only files no contract reads: neither holds the session. The failing
        # contract is reported once, without a block.
        told = self.stop()
        self.assertNotIn('decision', told)
        self.assertIn('watches-ci: FAIL', told['systemMessage'])
        self.assertEqual(self.stop(), {})
        self.edited('notes.md', 'docs/other.txt')
        self.edited('scratch.log', tool='Bash')
        self.assertEqual(self.stop(), {})
        # A contract with no inputs watches outside state: no edit in a session reaches it.
        self.behavior.write_text('regression\n')
        self.assertEqual(self.stop(), {})

    def test_writing_an_input_holds_the_session_for_that_contract_and_its_dependents_only(self):
        self.define('reads-result', ['./contract-test'], inputs=['result'])
        self.define('needs-reads-result', [sys.executable, '-c', 'print("dependent-ran")'], ['reads-result'])
        self.define('elsewhere', [sys.executable, '-c', 'raise SystemExit(1)'], inputs=['other/**/*.txt'])
        self.edited('result', tool='Bash')
        prompt = self.stop()
        self.assertEqual(prompt['decision'], 'block')
        self.assertIn('check needs-reads-result reads-result', prompt['reason'])
        self.assertNotIn('elsewhere', prompt['reason'])
        self.assertNotIn('--affected', prompt['reason'])
        # The named check the hook asks for is what lets the session stop, though 'elsewhere' still fails.
        self.successful('check', 'needs-reads-result', 'reads-result')
        self.assertEqual(self.stop(continuation=True), {})
        # Once its writes reach every contract, the session is asked for the whole affected check.
        self.edited('other/deep/x.txt')
        self.assertIn('check --affected', self.stop()['reason'])

    def test_a_contract_on_outside_state_never_holds_the_session_that_declared_or_edited_it(self):
        # A session that writes a watch on CI (its definition, or the verifier it reads) can't move CI by editing.
        verifier = self.project / '.contracts/verify_ci.py'
        verifier.parent.mkdir(parents=True, exist_ok=True)
        verifier.write_text('raise SystemExit(1)\n')
        self.define('ci-green', [sys.executable, '.contracts/verify_ci.py'], inputs=['.contracts/verify_ci.py'],
                    on=['contract.tick'])
        self.define('pr-merged', [sys.executable, '-c', 'raise SystemExit(1)'])
        self.assertEqual(self.cli('check', session=False).returncode, 1)
        self.edited('.contracts/regressions/ci-green.json', '.contracts/regressions/pr-merged.json',
                    '.contracts/verify_ci.py')
        told = self.stop()
        self.assertNotIn('decision', told)
        self.assertNotIn('decision', self.stop(continuation=True))

    def test_a_settled_drive_holds_the_session_only_for_contracts_its_writes_reach(self):
        self.define('elsewhere', [sys.executable, '-c', 'raise SystemExit(1)'], inputs=['other/*.txt'])
        self.assertEqual(self.cli('check', 'elsewhere', session=False).returncode, 1)
        cid = self.declare('result')
        self.successful('arm', cid)
        self.successful('iterate', cid)
        self.successful('mark', cid, '--proof', 'PASS expected-result exit 0')
        self.edited('result')
        settled = self.stop()
        if settled.get('decision') == 'block':
            self.assertNotIn('elsewhere', settled['reason'])
            self.assertNotIn('--affected', settled['reason'])

    def test_the_same_failures_with_no_new_edit_hold_the_session_once(self):
        self.define('reads-result', ['./contract-test'], inputs=['result'])
        self.behavior.write_text('regression\n')
        self.edited('result')
        self.assertEqual(self.stop()['decision'], 'block')
        self.assertEqual(self.cli('check', 'reads-result').returncode, 1)
        self.assertIn('Repair these failing contracts', self.stop(continuation=True)['reason'])
        # The agent changed nothing and checked again: the same failure is not a reason to hold it again.
        self.assertEqual(self.cli('check', 'reads-result').returncode, 1)
        released = self.stop(continuation=True)
        self.assertNotIn('decision', released)
        self.assertIn('reads-result', released.get('systemMessage', ''))
        # Nor does the next prompt start the loop over while nothing has changed.
        self.assertNotIn('decision', self.stop())
        # A new edit to what it reads is new work: the session is held for it again.
        self.behavior.write_text('regression again\n')
        self.edited('result')
        self.assertEqual(self.stop().get('decision'), 'block')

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
            'c-unit <- (none) [gate: unproven]', 'a-customer-flow <- c-unit [gate: unproven]',
            'b-admin-flow <- c-unit [gate: unproven]',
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

    def test_a_test_that_passes_and_cannot_be_made_to_fail_is_refused(self):
        refused = self.cli('declare', 'Always true', '--name', 'vacuous', '--test', 'true')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('has not been seen to fail', refused.stderr)
        self.assertFalse((self.project / '.contracts/regressions/vacuous.json').exists())
        still = self.cli('declare', 'Always true', '--name', 'vacuous', '--control', 'echo wrong > result',
                         '--test', 'true')
        self.assertEqual(still.returncode, 2)
        self.assertIn('your --control (the test still passed)', still.stderr)
        kept = self.successful('declare', 'Watches outside state', '--name', 'outside',
                               '--unqualified', 'CI is green now; no local control', '--test', 'true')
        self.assertIn('gate: unqualified', kept)
        saved = json.loads((self.project / '.contracts/regressions/outside.json').read_text())
        self.assertEqual(saved['qualified']['reason'], 'CI is green now; no local control')

    def test_pre_work_and_empty_world_both_qualify_a_gate(self):
        self.behavior.write_text('not yet\n')
        before = self.successful('declare', 'Declared before the work', '--name', 'pre-work',
                                 '--test', f'./{self.test.name}')
        self.assertIn('gate: pre-work (exit 1)', before)
        self.behavior.write_text('expected\n')
        emptied = self.successful('declare', 'Reads its input', '--name', 'empty-world', '--input', 'result',
                                  '--test', f'./{self.test.name}')
        self.assertIn('gate: empty-world', emptied)
        self.assertEqual(self.behavior.read_text(), 'expected\n', 'the control touched the real project')

    def test_mark_needs_a_verbatim_line_of_the_fresh_run_log(self):
        cid = self.declare()
        self.successful('iterate', cid)
        log = self.project / '.contract-runs/logs/expected-result.log'
        self.assertIn('PASS expected-result exit 0', log.read_text())
        paraphrase = self.cli('mark', cid, '--proof', 'It passed, the result matched what we wanted')
        self.assertEqual(paraphrase.returncode, 1, paraphrase.stdout + paraphrase.stderr)
        self.assertIn('quote at least one whole line', paraphrase.stderr)
        self.successful('mark', cid, '--proof', 'Run log: PASS expected-result exit 0')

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
        self.successful('mark', checkout, '--proof', 'Checkout fixture: PASS checkout exit 0')
        self.assertIn(f'Next ready contract is {confirmation}', self.stop()['reason'])
        self.successful('iterate', confirmation)
        self.successful('mark', confirmation, '--proof', 'PASS confirmation exit 0')
        self.successful('iterate', root)
        self.successful('mark', root, '--proof', 'Both child checks passed')
        self.assertIn(f'[satisfied] {root}', self.successful('status', root))

    def test_reference_waits_for_source_and_satisfied_inhibitor_blocks_mark(self):
        source = self.declare()
        reference = self.declare_contract('Reuse verified checkout evidence', '--action', f'contract:{source}')
        before_source = self.cli('iterate', reference)
        self.assertEqual(before_source.returncode, 1, before_source.stdout + before_source.stderr)
        self.successful('iterate', source)
        self.successful('mark', source, '--proof', 'PASS expected-result exit 0')
        self.successful('iterate', reference)
        self.successful('mark', reference, '--proof', 'Referenced evidence was satisfied')

        alternative = self.declare_contract('Alternative checkout', '--name', 'alternative',
                                            '--test', f'./{self.test.name}')
        decision = self.declare_contract('Accept the checkout policy', '--name', 'decision',
                                         '--inhibits', alternative, '--test', f'./{self.test.name}')
        self.successful('iterate', decision)
        self.successful('mark', decision, '--proof', 'PASS decision exit 0')
        self.successful('iterate', alternative)
        inhibited = self.cli('mark', alternative, '--proof', 'PASS alternative exit 0')
        self.assertEqual(inhibited.returncode, 1, inhibited.stdout + inhibited.stderr)
        self.assertIn('inhibit', (inhibited.stdout + inhibited.stderr).lower())

    def rule(self, name, **template):
        path = self.project / '.contracts/rules' / f'{name}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(template))
        return path

    def test_a_rule_expands_to_one_contract_per_case(self):
        (self.project / 'expired').write_text('ok\n')
        (self.project / 'revoked').write_text('broken\n')
        self.define('session-validation', ['./contract-test'])
        self.rule('session-redirect', cases=['revoked', 'expired'],
                  claim='A {case} session redirects to sign-in',
                  test=['sh', '-c', 'grep -qx ok {case}'], requires=['session-validation'], inputs=['{case}'])
        graph = self.successful('graph', session=False).splitlines()
        self.assertIn('session-redirect-expired <- session-validation [gate: unproven]', graph)
        self.assertIn('session-redirect-revoked <- session-validation [gate: unproven]', graph)
        red = self.cli('check', session=False)
        self.assertEqual(red.returncode, 1, red.stdout + red.stderr)
        self.assertIn('PASS session-redirect-expired A expired session redirects to sign-in', red.stdout)
        self.assertIn('FAIL session-redirect-revoked', red.stdout)
        removed = self.cli('remove', 'session-redirect-revoked', session=False)
        self.assertEqual(removed.returncode, 2)
        self.assertIn('Remove its case from that rule', removed.stderr)

    def test_a_rule_case_cannot_reuse_a_defined_name_and_cases_must_be_names(self):
        self.define('flow-a', ['./contract-test'])
        self.rule('flow', cases=['a'], claim='{case}', test=['true'])
        clash = self.cli('check', session=False)
        self.assertEqual(clash.returncode, 2)
        self.assertIn('flow-a from flow.json is already defined in .contracts/regressions/flow-a.json', clash.stderr)
        self.rule('flow', cases=['Bad Name'], claim='{case}', test=['true'])
        self.assertIn('cases must be a nonempty list', self.cli('graph', session=False).stderr)

    def test_writing_a_rule_input_or_the_rule_holds_the_session_for_its_cases(self):
        (self.project / 'expired').write_text('ok\n')
        self.rule('session-redirect', cases=['expired', 'revoked'], claim='A {case} session redirects',
                  test=['sh', '-c', 'grep -qx ok {case}'], inputs=['{case}'])
        self.edited('expired')
        held = self.stop()
        self.assertIn('check session-redirect-expired', held['reason'])
        self.assertNotIn('revoked', held['reason'])
        self.session = str(uuid4())
        self.edited('.contracts/rules/session-redirect.json')
        self.assertIn('check --affected', self.stop()['reason'])


if __name__ == '__main__':
    unittest.main()
