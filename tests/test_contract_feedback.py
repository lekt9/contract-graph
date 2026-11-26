import json
import subprocess
import sys
import unittest

from tests import test_contract_daemon


class FeedbackTest(unittest.TestCase):
    # Reuse the real daemon fixture and CLI without inheriting its test methods.
    setUp = test_contract_daemon.ContractDaemonTest.setUp
    git = test_contract_daemon.ContractDaemonTest.git
    commit = test_contract_daemon.ContractDaemonTest.commit
    declare = test_contract_daemon.ContractDaemonTest.declare
    run_cli = test_contract_daemon.ContractDaemonTest.run_cli
    deliveries = test_contract_daemon.ContractDaemonTest.deliveries
    fake_codex = test_contract_daemon.ContractDaemonTest.fake_codex

    def test_feedback_confirms_failures_and_requires_the_affected_deployment_to_pass(self):
        self.declare('checkout', 'assert open("policy.py").read() == "guest"',
                     on=['checkout.failed'], repair_paths=['policy.py'])
        self.declare('unrelated', 'raise AssertionError("unrelated subscriber should not run")',
                     on=['checkout.failed'])
        (self.project / 'policy.py').write_text('member')
        revision = self.commit()
        deployed = self.root / 'deployed.json'
        deployed.write_text(json.dumps({'revision': revision, 'status': 'FAIL'}))
        (self.project / '.contracts/journeys.json').write_text(json.dumps({
            'checkout': {'contract': 'checkout', 'topic': 'checkout.failed', 'confirmations': 2,
                         'probe': [sys.executable, '-c', 'import sys; print(open(sys.argv[1]).read())', str(deployed)]},
        }))
        self.commit()

        def observe(delivery):
            return json.loads(self.run_cli('observe', 'checkout', '--id', delivery))

        self.assertIsNone(observe('first')['incident'])
        self.assertIsNone(observe('first')['incident'])
        self.assertEqual(self.deliveries(), [])
        deployed.write_text(json.dumps({'revision': revision, 'status': 'PASS'}))
        self.assertIsNone(observe('transient-recovered')['incident'])
        deployed.write_text(json.dumps({'revision': revision, 'status': 'FAIL'}))
        self.assertIsNone(observe('new-first')['incident'])
        deployed.write_text(json.dumps({'revision': None, 'status': 'UNKNOWN'}))
        self.assertIsNone(observe('unknown-revision')['incident'])
        deployed.write_text(json.dumps({'revision': revision, 'status': 'FAIL'}))
        self.assertIsNone(observe('confirmed-start')['incident'])
        opened = observe('second')['incident']
        self.assertEqual(len(self.deliveries()), 1)
        self.assertEqual(observe('third')['incident']['id'], opened['id'])
        self.assertEqual(len(self.deliveries()), 1)

        self.fake_codex('Path("policy.py").write_text("guest")')
        self.run_cli('daemon', '--once', '--repair')
        self.assertEqual({name: row['status'] for name, row in self.deliveries()[0]['verification'].items()},
                         {'checkout': 'PASS'})

        (self.project / 'policy.py').write_text('guest')
        expected = self.commit()
        deployed.write_text(json.dumps({'revision': revision, 'status': 'PASS'}))
        self.run_cli('verify-recovery', 'checkout', '--revision', expected, '--id', 'wrong-release', expected=1)
        deployed.write_text(json.dumps({'revision': expected, 'status': 'FAIL'}))
        self.run_cli('verify-recovery', 'checkout', '--revision', expected, '--id', 'still-broken', expected=1)
        deployed.write_text(json.dumps({'revision': expected, 'status': 'PASS'}))
        closed = json.loads(self.run_cli('verify-recovery', 'checkout', '--revision', expected, '--id', 'restored'))
        self.assertEqual(closed['incident']['state'], 'resolved')
        self.assertEqual(closed['incident']['repair']['attempts'], 1)
        self.assertEqual(closed['incident']['repair']['tokens']['input_tokens'], 10)
        self.assertGreaterEqual(closed['incident']['recovery_seconds'], 0)

        deployed.write_text(json.dumps({'revision': expected, 'status': 'FAIL'}))
        self.assertIsNone(observe('recur-first')['incident'])
        later = observe('recur-second')['incident']
        self.assertEqual(later['recurs_from'], opened['id'])
        self.assertEqual(len(self.deliveries()), 2)
        state = json.loads(self.run_cli('journey-status', 'checkout'))
        self.assertEqual(state['incidents'][0]['state'], 'resolved')
        self.assertEqual(state['incidents'][1]['state'], 'open')

        deployed.write_text(json.dumps({'revision': expected, 'status': 'PASS'}))
        self.run_cli('verify-recovery', 'checkout', '--revision', expected, '--id', 'external-recovery')
        self.run_cli('daemon', '--once', '--repair')
        cancelled = self.deliveries()[1]
        self.assertEqual(cancelled['cancelled'], 'journey recovered')
        self.assertEqual(cancelled['repairs'], {})

    def test_improve_builds_two_app_milestones_and_preserves_the_first(self):
        self.declare('cart', 'from cart import total; assert total(3, 2) == 6',
                     on=['app.cart', 'app.checkout'], repair_paths=['cart.py'])
        self.declare('receipt', 'from receipt import order; assert order(3, 2) == {"total": 6}',
                     on=['app.checkout'], requires=['cart'], repair_paths=['receipt.py'])
        (self.project / 'cart.py').write_text('def total(price, quantity): return 0\n')
        (self.project / 'receipt.py').write_text('def order(price, quantity): return {}\n')
        self.commit()
        self.fake_codex('assert "cart.py" in prompt\nPath("cart.py").write_text("def total(price, quantity): return price * quantity\\n")')
        first = json.loads(self.run_cli('improve', 'app.cart', '--id', 'cart-build').splitlines()[-1])
        self.assertEqual(set(first['verification']), {'cart'})
        patch = (self.project / first['patch']).read_bytes()
        subprocess.run(['git', 'apply', '-'], input=patch, cwd=self.project, check=True)
        self.commit()

        self.fake_codex('assert "receipt.py" in prompt\nPath("receipt.py").write_text("from cart import total\\ndef order(price, quantity): return {\\"total\\": total(price, quantity)}\\n")')
        second = json.loads(self.run_cli('improve', 'app.checkout', '--id', 'checkout-build').splitlines()[-1])
        self.assertEqual(set(second['verification']), {'cart', 'receipt'})
        self.assertEqual(second['repairs']['receipt']['changed'], ['receipt.py'])
        subprocess.run(['git', 'apply', '-'], input=(self.project / second['patch']).read_bytes(),
                       cwd=self.project, check=True)
        self.commit()
        self.assertIn('PASS receipt', self.run_cli('check'))
        self.run_cli('improve', 'app.unknown', '--id', 'empty', expected=2)
