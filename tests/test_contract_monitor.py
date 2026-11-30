import json
import plistlib
import shutil
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / 'plugins/drive-contract/scripts/contract.py'


class ContractMonitor(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve()
        self.definitions = self.project / '.contracts' / 'regressions'
        self.definitions.mkdir(parents=True)
        self.prefix = [sys.executable, str(CLI), '--project', str(self.project)]
        self.env = dict(os.environ)
        self.env['PATH'] = str(self.project) + os.pathsep + os.environ.get('PATH', '')
        self.env['CODEX_THREAD_ID'] = 'inherited-thread-must-not-be-reused'

    def declare(self, name, **fields):
        test = fields.pop('test', [sys.executable, '-c', 'pass'])
        data = {'claim': f'{name} guarantee', 'test': test, **fields}
        (self.definitions / f'{name}.json').write_text(json.dumps(data))

    def run_cli(self, *args, expected=0):
        result = subprocess.run(
            [*self.prefix, *args], env=self.env, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout

    def receipts(self):
        return [json.loads(path.read_text()) for path in
                (self.project / '.contract-runs' / 'events').glob('*.json')]

    def test_event_fires_dependents_and_repair_wakes_once_until_recovery(self):
        self.declare('schema', on=['schema.updated'], verifier_inputs=[],
                     test=[sys.executable, '-c', 'from pathlib import Path; assert Path("schema.txt").read_text() == "ok"'])
        self.declare('client', uses_evidence_from=['schema'], requires=['support'], verifier_inputs=[])
        self.declare('support', verifier_inputs=[])
        self.declare('unrelated')
        source = self.project / 'schema.txt'
        source.write_text('broken')
        log = self.project / '.contract-runs' / 'agent-log'
        launcher = self.project / 'codex'
        launcher.write_text(
            f'#!{sys.executable}\n'
            'import json, os, sys\n'
            'from pathlib import Path\n'
            'assert "CODEX_THREAD_ID" not in os.environ\n'
            f'with Path({str(log)!r}).open("a") as log:\n'
            '    print(json.dumps({"argv": sys.argv[1:], "prompt": sys.stdin.read()}), file=log)\n'
            'if Path("repair-now").exists():\n'
            '    Path("schema.txt").write_text("ok")\n'
        )
        launcher.chmod(0o700)
        subprocess.run(['git', 'init', '-q'], cwd=self.project, check=True)
        subprocess.run(['git', 'add', '.'], cwd=self.project, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'fixture'], cwd=self.project, check=True)

        first = self.run_cli('event', 'schema.updated', '--id', 'delivery-1', '--repair', expected=1)
        self.assertIn('FAIL schema', first)
        self.assertIn('BLOCKED client', first)
        self.assertIn('PASS support', first)
        self.assertNotIn('unrelated guarantee', first)
        duplicate = self.run_cli('event', 'schema.updated', '--id', 'delivery-1', '--repair', expected=1)
        self.assertIn('Already processed', duplicate)
        self.run_cli('event', 'schema.updated', '--id', 'delivery-2', '--repair', expected=1)
        self.assertEqual(len(log.read_text().splitlines()), 1)

        source.write_text('ok')
        self.run_cli('check', 'schema')
        source.write_text('broken again')
        (self.project / 'repair-now').touch()
        self.run_cli('event', 'schema.updated', '--id', 'delivery-3', '--repair')
        self.assertEqual(source.read_text(), 'broken again')
        requests = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len(requests), 2)
        receipts = {receipt['delivery']: receipt for receipt in self.receipts()}
        self.assertEqual(requests[0]['argv'],
                         ['--ask-for-approval', 'never', 'exec', '--sandbox', 'workspace-write',
                          '--cd', receipts['delivery-1']['repair']['worktree'], '-'])
        self.assertIn('check schema', requests[0]['prompt'])
        self.assertEqual(len(receipts), 3)
        self.assertEqual(receipts['delivery-2']['repair']['state'], 'already-attempted')
        self.assertEqual(receipts['delivery-3']['recheck'], {'schema': 'PASS', 'support': 'PASS', 'client': 'PASS'})
        self.assertEqual(receipts['delivery-3']['repair']['state'], 'verified')
        self.run_cli('event', 'schema.updated', '--id', 'delivery-4', '--repair', expected=1)
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_watch_checks_changed_inputs_and_leaves_other_contracts_alone(self):
        self.declare('model', inputs=['model.txt'],
                     test=[sys.executable, '-c', 'from pathlib import Path; assert Path("model.txt").read_text() == "after"'])
        self.declare('report', requires=['model'])
        self.declare('other', inputs=['other.txt'])
        model = self.project / 'model.txt'
        model.write_text('before')
        (self.project / 'other.txt').write_text('unchanged')
        with subprocess.Popen(
            [*self.prefix, 'watch', '--interval', '0.05'],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'watch did not start')
                self.assertIn('Watching 2 contracts', process.stdout.readline())
                model.write_text('after')
                deadline = time.monotonic() + 5
                completed = []
                while not completed and time.monotonic() < deadline:
                    completed = [receipt for receipt in self.receipts() if receipt['state'] == 'completed']
                    if not completed:
                        time.sleep(0.05)
                self.assertEqual(len(completed), 1)
                receipt = completed[0]
                self.assertEqual(receipt['topic'], 'files.changed')
                self.assertEqual(receipt['changed_inputs'], {'model': ['model.txt']})
                self.assertEqual(receipt['results'], {'model': 'PASS', 'report': 'PASS'})
                self.assertNotIn('repair', receipt)
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_watch_with_settle_checks_once_after_a_run_of_edits(self):
        self.declare('model', inputs=['model.txt'])
        model = self.project / 'model.txt'
        model.write_text('v0')
        with subprocess.Popen(
            [*self.prefix, 'watch', '--interval', '0.05', '--settle', '0.6'],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'watch did not start')
                self.assertIn('0.6s after the last change', process.stdout.readline())
                for version in range(1, 6):
                    model.write_text(f'v{version}')
                    time.sleep(0.2)
                self.assertEqual(self.receipts(), [], 'checked while the edits were still coming')
                deadline = time.monotonic() + 5
                while not self.receipts() and time.monotonic() < deadline:
                    time.sleep(0.05)
                time.sleep(0.8)
                receipts = self.receipts()
                self.assertEqual(len(receipts), 1)
                self.assertEqual(receipts[0]['changed_inputs'], {'model': ['model.txt']})
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_tick_checks_tick_subscribers_once_per_window(self):
        self.declare('ci-green', on=['contract.tick'], test=[sys.executable, '-c', 'raise SystemExit(1)'])
        self.declare('file-bound', inputs=['x.txt'])
        first = self.run_cli('tick', '--every', '600', expected=1)
        self.assertIn('matched ci-green', first)
        self.assertIn('Already processed', self.run_cli('tick', '--every', '600', expected=1))
        self.assertEqual([receipt['checks'] for receipt in self.receipts()], [['ci-green']])
        self.run_cli('tick', '--every', '30', expected=2)

    def test_unresolved_reports_latest_failures_until_a_later_pass(self):
        sys.path.insert(0, str(CLI.parent))
        from monitor import unresolved
        flag = self.project / 'green'
        self.declare('ci-green', on=['contract.tick'],
                     test=[sys.executable, '-c', 'from pathlib import Path; assert Path("green").exists()'])
        self.run_cli('tick', '--every', '600', expected=1)
        found = unresolved(self.project)
        self.assertEqual(list(found), ['ci-green'])
        self.assertEqual(found['ci-green']['topic'], 'contract.tick')
        self.assertTrue(found['ci-green']['receipt'].endswith('.json'))
        flag.touch()
        self.run_cli('check', 'ci-green')
        self.assertEqual(unresolved(self.project), {})

    def test_service_install_dry_run_writes_a_kept_watcher_and_a_tick_timer(self):
        out = self.run_cli('service', 'install', '--dry-run', '--settle', '45', '--tick-every', '900')
        import plistlib
        plists = [plistlib.loads(chunk.split('\n', 1)[1].encode()) for chunk in out.split('# ')[1:]]
        watch, tick = plists
        self.assertTrue(watch['KeepAlive'])
        self.assertEqual(watch['ProgramArguments'][-3:], ['watch', '--settle', '45'])
        self.assertEqual(tick['StartInterval'], 900)
        self.assertEqual(tick['ProgramArguments'][-3:], ['tick', '--every', '900'])
        for job in plists:
            self.assertEqual(job['WorkingDirectory'], str(self.project))
            self.assertNotIn('--repair', job['ProgramArguments'])
            self.assertIn('/usr/bin', job['EnvironmentVariables']['PATH'])
            self.assertTrue(job['StandardOutPath'].startswith(str(self.project / '.contract-runs/service')))
        no_timer = self.run_cli('service', 'install', '--dry-run', '--tick-every', '0')
        self.assertEqual(no_timer.count('# '), 1)

    def test_repair_agent_is_codex_by_default_and_claude_on_request(self):
        sys.path.insert(0, str(CLI.parent))
        import repair
        os.environ.pop('CONTRACT_REPAIR_AGENT', None)
        self.assertEqual(repair.agent_command(self.project, 'check x')[:2], ['codex', '--ask-for-approval'])
        os.environ['CONTRACT_REPAIR_AGENT'] = 'claude'
        self.addCleanup(os.environ.pop, 'CONTRACT_REPAIR_AGENT', None)
        command = repair.agent_command(self.project, 'python3 contract.py check x')
        self.assertEqual(command[:2], ['claude', '-p'])
        self.assertIn('Bash(python3 contract.py check x)', command[-1])
        os.environ['CONTRACT_REPAIR_AGENT'] = 'other'
        with self.assertRaises(ValueError):
            repair.agent_command(self.project, 'check x')

    def test_session_start_hears_monitor_failures_once_without_being_held(self):
        self.declare('ci-green', on=['contract.tick'], test=[sys.executable, '-c', 'raise SystemExit(1)'])
        self.run_cli('tick', '--every', '600', expected=1)
        session = '0f2b6a3e-9c1d-4e5f-8a7b-6c5d4e3f2a1b'

        def hook(name):
            done = subprocess.run(
                [sys.executable, str(CLI.with_name('drive-hook.py')), '--codex'],
                input=json.dumps({'hook_event_name': name, 'cwd': str(self.project), 'session_id': session,
                                  'stop_hook_active': False}),
                capture_output=True, text=True, check=True)
            self.assertEqual(done.stderr, '')
            return json.loads(done.stdout) if done.stdout else {}

        started = hook('SessionStart')['hookSpecificOutput']
        self.assertEqual(started['hookEventName'], 'SessionStart')
        self.assertIn('ci-green: FAIL', started['additionalContext'])
        self.assertEqual(hook('SessionStart'), {})
        self.assertEqual(hook('Stop'), {})

    def installed_copy(self, version='9.9.9'):
        """The plugin as a plugin manager installs it: a versioned folder outside any git checkout."""
        cache = Path(tempfile.mkdtemp(prefix='plugin-cache-'))
        self.addCleanup(shutil.rmtree, cache, ignore_errors=True)
        copy = cache / 'drive-contract' / version
        shutil.copytree(CLI.parents[1], copy, ignore=shutil.ignore_patterns('__pycache__'))
        manifest = copy / '.claude-plugin/plugin.json'
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), 'version': version}))
        runtime = Path(tempfile.mkdtemp(prefix='contract-runtime-'))
        self.addCleanup(shutil.rmtree, runtime, ignore_errors=True)
        self.env['CONTRACT_RUNTIME_HOME'] = str(runtime)
        return cache, copy, runtime

    def test_a_service_installed_from_a_plugin_copy_survives_the_copy_being_deleted(self):
        self.declare('ok', test=[sys.executable, '-c', 'pass'], on=['contract.tick'])
        cache, copy, runtime = self.installed_copy()
        # What `service install` does before it writes the jobs.
        kept = subprocess.run(
            [sys.executable, '-c', 'import service; print(service.kept_script(copy=True))'],
            cwd=copy / 'scripts', env=self.env, capture_output=True, text=True, check=True).stdout.strip()
        self.assertTrue(kept.startswith(str(runtime)), kept)
        self.assertIn('9.9.9', kept)
        plan = subprocess.run([sys.executable, str(copy / 'scripts/contract.py'), '--project', str(self.project),
                               'service', 'install', '--dry-run'], env=self.env, capture_output=True, text=True)
        self.assertIn(kept, plan.stdout)
        self.assertNotIn(str(cache), plan.stdout)
        # The plugin manager upgrades and deletes the copy the service was installed from: the job still runs.
        shutil.rmtree(cache)
        ran = subprocess.run([sys.executable, '-B', kept, '--project', str(self.project), 'check'],
                             env=self.env, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertIn('PASS ok', ran.stdout)

    def test_a_service_installed_from_a_git_checkout_runs_the_checkout(self):
        kept = subprocess.run([sys.executable, '-c', 'import service; print(service.kept_script())'],
                              cwd=CLI.parent, env=self.env, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(kept, str(CLI))

    def test_service_status_says_when_a_job_runs_a_script_that_is_gone(self):
        agents = Path(tempfile.mkdtemp(prefix='launch-agents-'))
        self.addCleanup(shutil.rmtree, agents, ignore_errors=True)
        self.env['CONTRACT_LAUNCH_AGENTS'] = str(agents)
        listing = subprocess.run(
            [sys.executable, '-c', 'import json, sys, service; from pathlib import Path; '
             'print(json.dumps(service.labels(Path(sys.argv[1]))))', str(self.project)],
            cwd=CLI.parent, env=self.env, capture_output=True, text=True, check=True)
        label = json.loads(listing.stdout)['tick']
        gone = '/nowhere/drive-contract/1.0.0/scripts/contract.py'
        (agents / f'{label}.plist').write_bytes(plistlib.dumps({'Label': label, 'ProgramArguments': [
            sys.executable, '-B', gone, '--project', str(self.project), 'tick', '--every', '600']}))
        status = subprocess.run([*self.prefix, 'service', 'status'], env=self.env, capture_output=True, text=True)
        self.assertIn(f'tick runs {gone}, which is gone', status.stdout)
        self.assertIn('service install', status.stdout)

    def test_session_start_reports_many_monitor_failures_in_one_short_line(self):
        for index in range(12):
            self.declare(f'outside-state-watch-{index:02d}', on=['contract.tick'],
                         test=[sys.executable, '-c', 'raise SystemExit(1)'])
        self.run_cli('tick', '--every', '600', expected=1)
        done = subprocess.run(
            [sys.executable, str(CLI.with_name('drive-hook.py')), '--codex'],
            input=json.dumps({'hook_event_name': 'SessionStart', 'cwd': str(self.project),
                              'session_id': '1f2b6a3e-9c1d-4e5f-8a7b-6c5d4e3f2a1b', 'stop_hook_active': False}),
            capture_output=True, text=True, check=True)
        report = json.loads(done.stdout)['hookSpecificOutput']['additionalContext']
        self.assertNotIn('\n', report)
        # The summary is short however many fail; the detail command after it is as long as the install's path.
        summary, _, detail = report.partition(' Detail: ')
        self.assertLessEqual(len(summary), 250, report)
        self.assertTrue(detail.endswith('service status'), report)
        self.assertIn('12 standing contract', report)
        self.assertIn('service status', report)

    def notifier(self, *, fails=False):
        """A notify command that appends each message (title, then body) to a file, as the person's channel would."""
        inbox = self.project.parent / f'{self.project.name}-inbox'
        self.addCleanup(lambda: inbox.unlink(missing_ok=True))
        script = self.project.parent / f'{self.project.name}-notify'
        self.addCleanup(lambda: script.unlink(missing_ok=True))
        script.write_text(f'#!/bin/sh\n{{ echo "== $1"; cat; }} >> {inbox}\nexit {1 if fails else 0}\n')
        script.chmod(0o755)
        self.env['CONTRACT_NOTIFY_COMMAND'] = str(script)
        return inbox

    def messages(self, inbox):
        return [part for part in inbox.read_text().split('== ') if part] if inbox.exists() else []

    def test_the_person_is_notified_once_per_change_in_outside_state_failures(self):
        state = self.project / 'ci-state'
        state.write_text('red')
        self.declare('ci-green', on=['contract.tick'],
                     test=[sys.executable, '-c', 'import pathlib,sys; sys.exit(pathlib.Path("ci-state").read_text() != "green")'])
        self.declare('reads-file', inputs=['source.txt'], on=['files.changed'], test=[sys.executable, '-c', 'raise SystemExit(1)'])
        (self.project / 'source.txt').write_text('x')
        inbox = self.notifier()
        self.run_cli('tick', '--every', '600', expected=1)
        first = self.messages(inbox)
        self.assertEqual(len(first), 1, first)
        self.assertIn('ci-green', first[0])
        self.assertIn('FAIL', first[0])
        # A failure on files a session edits is the session's to see, not a ping.
        self.run_cli('event', 'files.changed', '--id', 'edit-1', expected=1)
        self.assertNotIn('reads-file', ''.join(self.messages(inbox)))
        # Nothing changed: no second message.
        self.run_cli('event', 'contract.tick', '--id', 'tick-2', expected=1)
        self.assertEqual(len(self.messages(inbox)), 1)
        # CI went green: one message saying so.
        state.write_text('green')
        self.run_cli('event', 'contract.tick', '--id', 'tick-3')
        latest = self.messages(inbox)
        self.assertEqual(len(latest), 2, latest)
        self.assertIn('ci-green', latest[1])
        self.assertIn('passing', latest[1].lower())

    def test_a_notification_that_fails_to_send_is_tried_again_next_tick(self):
        self.declare('ci-green', on=['contract.tick'], test=[sys.executable, '-c', 'raise SystemExit(1)'])
        inbox = self.notifier(fails=True)
        self.run_cli('tick', '--every', '600', expected=1)
        self.assertEqual(len(self.messages(inbox)), 1)
        self.run_cli('event', 'contract.tick', '--id', 'tick-2', expected=1)
        self.assertEqual(len(self.messages(inbox)), 2)

    def test_a_failure_that_passes_on_retry_is_a_flake_not_a_failure(self):
        counter = self.project / 'runs'
        self.declare('flaky', on=['contract.tick'], test=[sys.executable, '-c',
                     'from pathlib import Path; p = Path("runs"); n = int(p.read_text() or 0) if p.exists() else 0; '
                     'p.write_text(str(n + 1)); raise SystemExit(0 if n else 1)'])
        self.run_cli('tick', '--every', '600')
        receipt = self.receipts()[0]
        self.assertEqual(receipt['results'], {'flaky': 'PASS'})
        self.assertEqual(receipt['flakes'], ['flaky'])
        self.assertEqual(counter.read_text(), '2')

    def test_environmental_failures_are_classified_and_never_repaired(self):
        self.declare('reach-api', on=['contract.tick'], verifier_inputs=[],
                     test=[sys.executable, '-c', 'print("curl: (6) Could not resolve host: api.example"); raise SystemExit(6)'])
        self.declare('wrong-sum', on=['contract.tick'], verifier_inputs=[],
                     test=[sys.executable, '-c', 'print("AssertionError: 2 + 2 != 5"); raise SystemExit(1)'])
        self.run_cli('tick', '--every', '600', expected=1)
        receipt = self.receipts()[0]
        self.assertEqual(receipt['failures']['reach-api']['class'], 'environmental')
        self.assertEqual(receipt['failures']['wrong-sum']['class'], 'deterministic')
        self.assertIn('Could not resolve host', receipt['failures']['reach-api']['line'])
        sys.path.insert(0, str(CLI.parent))
        from monitor import failure_report
        _, systemic = failure_report(receipt['results'], {}, 3)
        self.assertIsNone(systemic)

    def test_many_contracts_failing_one_way_trip_the_circuit_breaker(self):
        for index in range(4):
            self.declare(f'call-{index}', on=['contract.tick'], verifier_inputs=[],
                         test=[sys.executable, '-c', f'print("error: node at 127.0.0.1:{7700 + index} returned status 418"); '
                               'raise SystemExit(1)'])
        self.declare('fine', on=['contract.tick'])
        out = self.run_cli('tick', '--every', '600', expected=1)
        self.assertIn('Systemic: 4 contracts fail with one cause (same failure)', out)
        receipt = self.receipts()[0]
        self.assertEqual(receipt['systemic']['contracts'], [f'call-{index}' for index in range(4)])
        sys.path.insert(0, str(CLI.parent))
        from monitor import unresolved
        self.assertEqual({finding.get('systemic') for finding in unresolved(self.project).values()}, {'same failure'})

    def test_watch_sees_a_rule_edit_and_checks_its_generated_contracts(self):
        rules = self.project / '.contracts/rules'
        rules.mkdir(parents=True)
        (self.project / 'a.txt').write_text('x')
        rule = rules / 'files.json'
        rule.write_text(json.dumps({'cases': ['a'], 'claim': '{case} exists', 'test': ['test', '-f', '{case}.txt'],
                                    'inputs': ['{case}.txt']}))
        with subprocess.Popen([*self.prefix, 'watch', '--interval', '0.05'], env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], 'watch did not start')
                self.assertIn('Watching 1 contracts', process.stdout.readline())
                rule.write_text(json.dumps({'cases': ['a'], 'claim': 'file {case} exists',
                                            'test': ['test', '-f', '{case}.txt'], 'inputs': ['{case}.txt']}))
                deadline = time.monotonic() + 5
                while not [r for r in self.receipts() if r['state'] == 'completed'] and time.monotonic() < deadline:
                    time.sleep(0.05)
                receipt = [r for r in self.receipts() if r['state'] == 'completed'][0]
                self.assertEqual(receipt['changed_inputs'], {'files-a': ['.contracts/rules/files.json']})
                self.assertEqual(receipt['results'], {'files-a': 'PASS'})
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == '__main__':
    unittest.main()
